"""Unit tests for host OS file dialog (no real GUI)."""

from __future__ import annotations

from dataclasses import replace
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from podcast_mcp.gui.host_file_dialog import (
    HostPickResult,
    _normalize_chosen,
    _normalize_save_path,
    pick_episode_project_path,
    pick_folder,
    pick_save_path,
)
from podcast_mcp.models.episode import EPISODE_PROJECT_FILENAME
from podcast_mcp.util import process
from podcast_mcp.util.host_platform import GENERIC_POSIX, IOS, LINUX, MACOS, WINDOWS
from podcast_mcp.util.project_file_extension import PROJECT_FILE_EXTENSION


def test_normalize_chosen_empty_is_cancelled() -> None:
    assert _normalize_chosen("") == HostPickResult(cancelled=True)
    assert _normalize_chosen("   ") == HostPickResult(cancelled=True)


def test_normalize_chosen_wrong_basename(tmp_path: Path) -> None:
    junk = tmp_path / "junk.json"
    junk.write_text("{}", encoding="utf-8")
    out = _normalize_chosen(str(junk))
    assert out.path == str(junk.resolve())
    assert out.detail is None


def test_normalize_chosen_directory(tmp_path: Path) -> None:
    out = _normalize_chosen(str(tmp_path))
    assert out.path == str((tmp_path / "episode.sharecut").resolve())


def test_normalize_chosen_valid_file(tmp_path: Path) -> None:
    target = tmp_path / "episode.sharecut"
    target.write_text("{}", encoding="utf-8")
    out = _normalize_chosen(str(target))
    assert out.path == str(target.resolve())


def test_pick_unknown_platform(host) -> None:
    host(replace(GENERIC_POSIX, system_label="Plan9"))
    out = pick_episode_project_path()
    assert out.unavailable
    assert out.detail == "No OS file dialog for platform 'Plan9'; paste the path instead."


def test_ios_has_no_file_dialog_and_never_spawns_one(monkeypatch: pytest.MonkeyPatch, host) -> None:
    host(IOS)
    monkeypatch.setattr(process, "run", lambda *_a, **_k: pytest.fail("spawned a dialog"))
    assert pick_episode_project_path() == HostPickResult(
        unavailable=True,
        detail="No OS file dialog for platform 'iOS'; paste the path instead.",
    )
    assert pick_folder() == HostPickResult(
        unavailable=True,
        detail="No OS folder dialog for platform 'iOS'; paste the path instead.",
    )
    assert pick_save_path("ep.mp3") == HostPickResult(
        unavailable=True,
        detail="No OS save dialog for platform 'iOS'.",
    )


def test_pick_linux_unavailable(monkeypatch: pytest.MonkeyPatch, host) -> None:
    host(LINUX)
    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.shutil.which",
        lambda _name: None,
    )
    out = pick_episode_project_path()
    assert out.unavailable
    assert out.detail is not None
    assert "zenity" in out.detail


def test_pick_linux_zenity_cancel(monkeypatch: pytest.MonkeyPatch, host) -> None:
    host(LINUX)
    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.shutil.which",
        lambda name: "/usr/bin/zenity" if name == "zenity" else None,
    )

    def _run(*_args, **_kwargs):
        return MagicMock(returncode=1, stdout="", stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    out = pick_episode_project_path()
    assert out.cancelled


def test_pick_linux_zenity_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host) -> None:
    host(LINUX)
    target = tmp_path / "episode.sharecut"
    target.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.shutil.which",
        lambda name: "/usr/bin/zenity" if name == "zenity" else None,
    )

    def _run(*_args, **_kwargs):
        return MagicMock(returncode=0, stdout=f"{target}\n", stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    out = pick_episode_project_path()
    assert out.path == str(target.resolve())


def test_pick_macos_cancel(monkeypatch: pytest.MonkeyPatch, host) -> None:
    host(MACOS)

    def _run(*_args, **_kwargs):
        return MagicMock(returncode=0, stdout="\n", stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    out = pick_episode_project_path()
    assert out.cancelled


def test_pick_macos_nonzero_empty_is_unavailable(monkeypatch: pytest.MonkeyPatch, host) -> None:
    host(MACOS)

    def _run(*_args, **_kwargs):
        return MagicMock(returncode=1, stdout="", stderr="osascript: failed")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    out = pick_episode_project_path()
    assert out.unavailable
    assert out.detail == "osascript: failed"
    assert not out.cancelled


def test_pick_macos_osascript_missing(monkeypatch: pytest.MonkeyPatch, host) -> None:
    host(MACOS)

    def _run(*_args, **_kwargs):
        raise FileNotFoundError("osascript")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    out = pick_episode_project_path()
    assert out.unavailable
    assert out.detail is not None
    assert "osascript" in out.detail

    def _run(*_args, **_kwargs):
        raise process.TimeoutExpired(cmd=["osascript"], timeout=1)

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    out = pick_episode_project_path()
    assert out.cancelled
    assert out.detail is not None


def test_pick_windows_ok(tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host) -> None:
    host(WINDOWS)
    target = tmp_path / "episode.sharecut"
    target.write_text("{}", encoding="utf-8")
    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.shutil.which",
        lambda name: "/bin/powershell" if name == "powershell" else None,
    )

    def _run(*_args, **_kwargs):
        return MagicMock(returncode=0, stdout=str(target), stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    out = pick_episode_project_path()
    assert out.path == str(target.resolve())


def _which_only(name: str):
    return lambda candidate: f"/usr/bin/{name}" if candidate == name else None


def test_pick_folder_unknown_platform(host) -> None:
    host(replace(GENERIC_POSIX, system_label="Plan9"))
    assert pick_folder().unavailable


def test_pick_folder_linux_zenity_asks_for_a_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host
) -> None:
    host(LINUX)
    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.shutil.which", _which_only("zenity"))
    seen: list[list[str]] = []

    def _run(argv, **_kwargs):
        seen.append(argv)
        return MagicMock(returncode=0, stdout=f"{tmp_path}\n", stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    out = pick_folder()
    assert out.path == str(tmp_path.resolve())
    assert "--directory" in seen[0]


def test_pick_folder_linux_kdialog_asks_for_a_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host
) -> None:
    host(LINUX)
    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.shutil.which", _which_only("kdialog"))
    seen: list[list[str]] = []

    def _run(argv, **_kwargs):
        seen.append(argv)
        return MagicMock(returncode=0, stdout=f"{tmp_path}\n", stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    assert pick_folder().path == str(tmp_path.resolve())
    assert "--getexistingdirectory" in seen[0]


def test_pick_folder_linux_cancel_and_missing_tools(monkeypatch: pytest.MonkeyPatch, host) -> None:
    host(LINUX)
    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.shutil.which", _which_only("zenity"))
    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.process.run",
        lambda *_a, **_k: MagicMock(returncode=1, stdout="", stderr=""),
    )
    assert pick_folder().cancelled
    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.shutil.which", lambda _n: None)
    assert pick_folder().unavailable


def test_pick_folder_macos_chooses_a_folder(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host
) -> None:
    host(MACOS)
    seen: list[list[str]] = []

    def _run(argv, **_kwargs):
        seen.append(argv)
        return MagicMock(returncode=0, stdout=f"{tmp_path}/\n", stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    assert pick_folder().path == str(tmp_path.resolve())
    assert "choose folder" in seen[0][-1]


def test_pick_folder_macos_cancel_and_failure(monkeypatch: pytest.MonkeyPatch, host) -> None:
    host(MACOS)
    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.process.run",
        lambda *_a, **_k: MagicMock(returncode=0, stdout="\n", stderr=""),
    )
    assert pick_folder().cancelled
    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.process.run",
        lambda *_a, **_k: MagicMock(returncode=1, stdout="", stderr="osascript: failed"),
    )
    out = pick_folder()
    assert out.unavailable
    assert out.detail == "osascript: failed"


def test_pick_folder_windows_uses_the_folder_browser(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host
) -> None:
    host(WINDOWS)
    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.shutil.which", _which_only("powershell"))
    seen: list[list[str]] = []

    def _run(argv, **_kwargs):
        seen.append(argv)
        return MagicMock(returncode=0, stdout=str(tmp_path), stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    assert pick_folder().path == str(tmp_path.resolve())
    assert "FolderBrowserDialog" in seen[0][-1]
    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.shutil.which", lambda _n: None)
    assert pick_folder().unavailable


def test_project_file_extension_is_spelled_once_in_every_platform_dialog(
    monkeypatch: pytest.MonkeyPatch, host
) -> None:
    assert f"episode.{PROJECT_FILE_EXTENSION}" == EPISODE_PROJECT_FILENAME
    seen: list[str] = []

    def _run(argv, **_kwargs):
        seen.append(" ".join(argv))
        return MagicMock(returncode=1, stdout="", stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.shutil.which", lambda name: f"/usr/bin/{name}"
    )
    for platform in (MACOS, WINDOWS, LINUX):
        host(platform)
        pick_episode_project_path()
    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.shutil.which",
        lambda name: "/usr/bin/kdialog" if name == "kdialog" else None,
    )
    pick_episode_project_path()
    assert len(seen) == 4
    assert all(
        f"*.{PROJECT_FILE_EXTENSION}" in call or f'"{PROJECT_FILE_EXTENSION}"' in call
        for call in seen
    )


def test_normalize_save_path_handles_cancel_control_chars_and_new_files(tmp_path: Path) -> None:
    assert _normalize_save_path(None) == HostPickResult(cancelled=True)
    assert _normalize_save_path("   \r\n\0") == HostPickResult(cancelled=True)
    assert _normalize_save_path(f"{tmp_path / 'bad'}\0mid.mp3").unavailable

    target = tmp_path / "does-not-exist-yet.mp3"
    assert not target.exists()
    out = _normalize_save_path(f"  {target}\r\n\0")
    assert out == HostPickResult(path=str(target.resolve()))


def test_pick_save_path_unknown_platform(host) -> None:
    host(replace(GENERIC_POSIX, system_label="Plan9"))
    out = pick_save_path("ep.mp3")
    assert out.unavailable
    assert out.detail == "No OS save dialog for platform 'Plan9'."


def test_pick_save_path_macos_uses_argv_and_handles_cancel_and_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host
) -> None:
    host(MACOS)
    seen_argv: list[list[str]] = []
    dest = tmp_path / "renamed-copy.mp3"

    def _run(argv, **_kwargs):
        seen_argv.append(argv)
        return MagicMock(returncode=0, stdout=f"{dest}\n", stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    dirty_name = '-"weird"\'name\n\0\x07.mp3'
    dirty_title = 'Save "copy"\r\n\0'
    out = pick_save_path(dirty_name, title=dirty_title)
    assert out == HostPickResult(path=str(dest.resolve()))

    argv = seen_argv[0]
    assert argv[0:3] == ["osascript", "-e", argv[2]]
    assert argv[3] == "--"
    assert argv[4] == 'Save "copy"'
    assert argv[5] == '-"weird"\'name.mp3'
    assert "weird" not in argv[2]
    assert 'Save "copy"' not in argv[2]
    assert "choose file name" in argv[2]

    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.process.run",
        lambda *_a, **_k: MagicMock(returncode=0, stdout="\n", stderr=""),
    )
    assert pick_save_path("ep.mp3").cancelled

    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.process.run",
        lambda *_a, **_k: MagicMock(returncode=1, stdout="", stderr="osascript: failed"),
    )
    failed = pick_save_path("ep.mp3")
    assert failed.unavailable
    assert failed.detail == "osascript: failed"


def test_pick_save_path_windows_uses_env_vars_and_overwrite_prompt(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host
) -> None:
    host(WINDOWS)
    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.shutil.which", _which_only("powershell"))
    seen: list[tuple[list[str], dict[str, str] | None]] = []
    dest = tmp_path / "renamed-copy.mp3"

    def _run(argv, **kwargs):
        seen.append((argv, kwargs.get("env")))
        return MagicMock(returncode=0, stdout=f"{dest}\r\n", stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    dirty_name = 'ep\'s "$copy"\n\0.mp3'
    dirty_title = "Save 'copy'\r\n"
    out = pick_save_path(dirty_name, title=dirty_title)
    assert out == HostPickResult(path=str(dest.resolve()))

    argv, env = seen[0]
    ps_script = argv[-1]
    assert "SaveFileDialog" in ps_script
    assert "$d.OverwritePrompt = $true" in ps_script
    assert "$env:SHARECUT_DIALOG_TITLE" in ps_script
    assert "$env:SHARECUT_DIALOG_FILENAME" in ps_script
    assert "ep's" not in ps_script
    assert env is not None
    assert env["SHARECUT_DIALOG_TITLE"] == "Save 'copy'"
    assert env["SHARECUT_DIALOG_FILENAME"] == 'ep\'s "$copy".mp3'

    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.process.run",
        lambda *_a, **_k: MagicMock(returncode=0, stdout="", stderr=""),
    )
    assert pick_save_path("ep.mp3").cancelled

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.shutil.which", lambda _n: None)
    assert pick_save_path("ep.mp3").unavailable


def test_pick_save_path_linux_zenity_kdialog_cancel_and_missing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, host
) -> None:
    host(LINUX)
    dest = tmp_path / "custom.mp3"
    seen: list[list[str]] = []

    def _run(argv, **_kwargs):
        seen.append(argv)
        return MagicMock(returncode=0, stdout=f"{dest}\n", stderr="")

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.process.run", _run)
    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.shutil.which", _which_only("zenity"))
    assert pick_save_path("-leading-dash.mp3\0", title="Save copy\n") == HostPickResult(
        path=str(dest.resolve())
    )
    assert seen[0] == [
        "/usr/bin/zenity",
        "--file-selection",
        "--save",
        "--confirm-overwrite",
        "--title=Save copy",
        "--filename=-leading-dash.mp3",
    ]

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.shutil.which", _which_only("kdialog"))
    assert pick_save_path("-ep.mp3", title="Save copy") == HostPickResult(path=str(dest.resolve()))
    assert seen[1] == [
        "/usr/bin/kdialog",
        "--getsavefilename",
        "./-ep.mp3",
        "--title",
        "Save copy",
    ]

    monkeypatch.setattr(
        "podcast_mcp.gui.host_file_dialog.process.run",
        lambda *_a, **_k: MagicMock(returncode=1, stdout="", stderr=""),
    )
    assert pick_save_path("ep.mp3").cancelled

    monkeypatch.setattr("podcast_mcp.gui.host_file_dialog.shutil.which", lambda _n: None)
    assert pick_save_path("ep.mp3").unavailable
