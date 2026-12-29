#!/usr/bin/env python3
from __future__ import annotations

import shutil
import sys
import urllib.error
import urllib.request
from pathlib import Path

PLUGIN = "linuxdeploy-plugin-appimage-x86_64/linuxdeploy-plugin-appimage.AppImage"
DOWNLOADS = {
    "AppRun-x86_64": "https://github.com/tauri-apps/binary-releases/releases/download/apprun-old/AppRun-x86_64",
    PLUGIN: "https://github.com/linuxdeploy/linuxdeploy-plugin-appimage/releases/download/continuous/linuxdeploy-plugin-appimage-x86_64.AppImage",
}


def stage(source: Path, destination: Path, *, emulated: bool) -> None:
    for name, url in DOWNLOADS.items():
        old = source / name
        new = destination / name
        if name == PLUGIN and not emulated and not old.is_file():
            continue
        new.parent.mkdir(parents=True, exist_ok=True)
        if old.is_file():
            shutil.copyfile(old, new)
        else:
            for attempt in range(3):
                try:
                    with (
                        urllib.request.urlopen(url, timeout=60) as response,
                        new.open("wb") as output,
                    ):
                        shutil.copyfileobj(response, output)
                    break
                except urllib.error.URLError:
                    if attempt == 2:
                        raise
        new.chmod(0o755)
    if emulated:
        normalize(destination / PLUGIN)


def normalize(image: Path) -> None:
    """Clear the AppImage marker bytes of a copy, so an emulated Docker host can run it."""
    with image.open("r+b") as stream:
        header = stream.read(20)
        if (
            header[:4] != b"\x7fELF"
            or header[4:6] != b"\x02\x01"
            or header[8:11] != b"AI\x02"
            or header[18:20] != b"\x3e\x00"
        ):
            raise ValueError("AppImage has an unexpected ELF header")
        stream.seek(8)
        stream.write(b"\0\0\0")


if __name__ == "__main__":
    if sys.argv[1] == "stage":
        stage(Path(sys.argv[2]), Path(sys.argv[3]), emulated=sys.argv[4] == "1")
    elif sys.argv[1] == "normalize":
        normalize(Path(sys.argv[2]))
    else:
        raise ValueError("expected stage or normalize")
