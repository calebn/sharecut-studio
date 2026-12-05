"""Host OS file dialog for picking episode.sharecut (loopback GUI).

Runs outside the browser: Chromium/Safari never expose filesystem paths.
Callers must keep this loopback-only — the dialog is a privileged local agent.
"""

from __future__ import annotations

import shutil
import threading
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from podcast_mcp.project.io import EPISODE_PROJECT_FILENAME, resolve_project_path
from podcast_mcp.util import host_platform, process
from podcast_mcp.util.project_file_extension import PROJECT_FILE_EXTENSION

_DIALOG_TIMEOUT_SEC = 600.0
HOST_PICK_LOCK = threading.Lock()


@dataclass(frozen=True)
class HostPickResult:
    """Outcome of an OS open-file dialog."""

    path: str | None = None
    cancelled: bool = False
    unavailable: bool = False
    detail: str | None = None


def pick_episode_project_path() -> HostPickResult:
    """Show a native open dialog filtered toward episode.sharecut.

    Returns a path string when the user confirms, ``cancelled`` on dismiss,
    or ``unavailable`` when no dialog tool exists (e.g. headless Linux).
    Basename and existence are gated by the pick route, not here.
    """
    row = host_platform.current()
    if row.file_dialog == "osascript":
        return _pick_macos()
    if row.file_dialog == "powershell":
        return _pick_windows()
    if row.file_dialog == "zenity":
        return _pick_linux()
    return HostPickResult(
        unavailable=True,
        detail=f"No OS file dialog for platform {row.system_label!r}; paste the path instead.",
    )


def pick_folder(*, for_export_copy: bool = False) -> HostPickResult:
    """Show a native choose-folder dialog and return the folder path in ``path``.

    Same outcomes as :func:`pick_episode_project_path`; the folder is not checked here.
    """
    row = host_platform.current()
    if row.file_dialog == "osascript":
        return _pick_folder_macos(for_export_copy=for_export_copy)
    if row.file_dialog == "powershell":
        return _pick_folder_windows(for_export_copy=for_export_copy)
    if row.file_dialog == "zenity":
        return _pick_folder_linux(for_export_copy=for_export_copy)
    return HostPickResult(
        unavailable=True,
        detail=f"No OS folder dialog for platform {row.system_label!r}; paste the path instead.",
    )


def _normalize_folder(raw: str | None) -> HostPickResult:
    text = (raw or "").strip().strip("\0")
    if not text:
        return HostPickResult(cancelled=True)
    return HostPickResult(path=str(Path(text).expanduser().resolve()))


def _normalize_chosen(raw: str | None) -> HostPickResult:
    text = (raw or "").strip().strip("\0")
    if not text:
        return HostPickResult(cancelled=True)
    return HostPickResult(path=str(resolve_project_path(text)))


def _run_dialog_process(argv: list[str]) -> HostPickResult | process.CompletedProcess[Any]:
    try:
        return process.run(
            argv,
            capture_output=True,
            text=True,
            timeout=_DIALOG_TIMEOUT_SEC,
            check=False,
        )
    except process.TimeoutExpired:
        return HostPickResult(cancelled=True, detail="File dialog timed out.")
    except FileNotFoundError:
        name = Path(argv[0]).name
        return HostPickResult(
            unavailable=True,
            detail=f"{name} not found; paste the path to episode.sharecut.",
        )


def _pick_macos() -> HostPickResult:
    script = f"""
try
  set theFile to choose file with prompt "Open {EPISODE_PROJECT_FILENAME}" ¬
    of type {{"{PROJECT_FILE_EXTENSION}"}}
  return POSIX path of theFile
on error number -128
  return ""
end try
"""
    completed = _run_dialog_process(["osascript", "-e", script])
    if isinstance(completed, HostPickResult):
        return completed
    stdout = (completed.stdout or "").strip()
    if completed.returncode != 0 and not stdout:
        err = (completed.stderr or "").strip()
        return HostPickResult(
            unavailable=True,
            detail=err or "File dialog failed; paste the path instead.",
        )
    return _normalize_chosen(completed.stdout)


def _pick_windows() -> HostPickResult:
    # STA apartment required for WinForms OpenFileDialog.
    ps = f"""
Add-Type -AssemblyName System.Windows.Forms | Out-Null
$d = New-Object System.Windows.Forms.OpenFileDialog
$d.Filter = 'Episode project|{EPISODE_PROJECT_FILENAME}|ShareCut project (*.{PROJECT_FILE_EXTENSION})|*.{PROJECT_FILE_EXTENSION}'
$d.Title = 'Open episode project'
$d.FileName = '{EPISODE_PROJECT_FILENAME}'
$d.CheckFileExists = $true
$r = $d.ShowDialog()
if ($r -eq [System.Windows.Forms.DialogResult]::OK) {{
  Write-Output $d.FileName
}}
"""
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        return HostPickResult(
            unavailable=True,
            detail="PowerShell not found; paste the path to episode.sharecut.",
        )
    completed = _run_dialog_process([exe, "-NoProfile", "-STA", "-Command", ps])
    if isinstance(completed, HostPickResult):
        return completed
    if completed.returncode != 0 and not (completed.stdout or "").strip():
        return HostPickResult(
            cancelled=True,
            detail=(completed.stderr or "").strip() or None,
        )
    return _normalize_chosen(completed.stdout)


def _pick_linux() -> HostPickResult:
    zenity = shutil.which("zenity")
    if zenity:
        return _run_linux_dialog(
            [
                zenity,
                "--file-selection",
                "--title=Open episode project",
                f"--file-filter={EPISODE_PROJECT_FILENAME} | {EPISODE_PROJECT_FILENAME}",
                f"--file-filter=ShareCut project | *.{PROJECT_FILE_EXTENSION}",
            ]
        )
    kdialog = shutil.which("kdialog")
    if kdialog:
        return _run_linux_dialog(
            [
                kdialog,
                "--getopenfilename",
                ".",
                f"{EPISODE_PROJECT_FILENAME}|*.{PROJECT_FILE_EXTENSION}",
            ]
        )
    return HostPickResult(
        unavailable=True,
        detail=(
            "No OS file dialog available (install zenity or kdialog); "
            "paste the path to episode.sharecut."
        ),
    )


def _run_linux_dialog(argv: list[str]) -> HostPickResult:
    completed = _run_dialog_process(argv)
    if isinstance(completed, HostPickResult):
        return completed
    # zenity/kdialog: exit 1 = cancel
    if completed.returncode != 0:
        return HostPickResult(cancelled=True)
    return _normalize_chosen(completed.stdout)


def _pick_folder_macos(*, for_export_copy: bool) -> HostPickResult:
    title = "Save an export copy to" if for_export_copy else "Move the episode to"
    script = """
try
  set theFolder to choose folder with prompt "Move the episode to"
  return POSIX path of theFolder
on error number -128
  return ""
end try
"""
    script = script.replace("Move the episode to", title)
    completed = _run_dialog_process(["osascript", "-e", script])
    if isinstance(completed, HostPickResult):
        return completed
    stdout = (completed.stdout or "").strip()
    if completed.returncode != 0 and not stdout:
        err = (completed.stderr or "").strip()
        return HostPickResult(
            unavailable=True,
            detail=err or "Folder dialog failed; paste the path instead.",
        )
    return _normalize_folder(completed.stdout)


def _pick_folder_windows(*, for_export_copy: bool) -> HostPickResult:
    title = "Save an export copy to" if for_export_copy else "Move the episode to"
    ps = """
Add-Type -AssemblyName System.Windows.Forms | Out-Null
$d = New-Object System.Windows.Forms.FolderBrowserDialog
$d.Description = 'Move the episode to'
$r = $d.ShowDialog()
if ($r -eq [System.Windows.Forms.DialogResult]::OK) {
  Write-Output $d.SelectedPath
}
"""
    ps = ps.replace("Move the episode to", title)
    exe = shutil.which("powershell") or shutil.which("pwsh")
    if not exe:
        return HostPickResult(
            unavailable=True,
            detail="PowerShell not found; paste the folder path.",
        )
    completed = _run_dialog_process([exe, "-NoProfile", "-STA", "-Command", ps])
    if isinstance(completed, HostPickResult):
        return completed
    if completed.returncode != 0 and not (completed.stdout or "").strip():
        return HostPickResult(cancelled=True, detail=(completed.stderr or "").strip() or None)
    return _normalize_folder(completed.stdout)


def _pick_folder_linux(*, for_export_copy: bool) -> HostPickResult:
    title = "Save an export copy to" if for_export_copy else "Move the episode to"
    zenity = shutil.which("zenity")
    if zenity:
        argv = [zenity, "--file-selection", "--directory", f"--title={title}"]
    else:
        kdialog = shutil.which("kdialog")
        if not kdialog:
            return HostPickResult(
                unavailable=True,
                detail="No OS folder dialog available (install zenity or kdialog); paste the folder path.",
            )
        argv = [kdialog, "--getexistingdirectory", "."]
        if for_export_copy:
            argv.extend(["--title", title])
    completed = _run_dialog_process(argv)
    if isinstance(completed, HostPickResult):
        return completed
    if completed.returncode != 0:
        return HostPickResult(cancelled=True)
    return _normalize_folder(completed.stdout)
