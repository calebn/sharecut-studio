#!/usr/bin/env python3
"""Run the native CLI from a macOS DMG or a Windows NSIS installer."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path


def one_bundle(bundle_dir: Path, pattern: str) -> Path:
    matches = sorted(bundle_dir.glob(pattern))
    if len(matches) != 1:
        raise FileNotFoundError(
            f"Expected exactly one {pattern} in {bundle_dir}, found {len(matches)}"
        )
    return matches[0]


@contextmanager
def packaged_launcher(bundle_kind: str, bundle_dir: Path, scratch: Path) -> Iterator[list[str]]:
    if bundle_kind == "nsis":
        installer = one_bundle(bundle_dir, "*-setup.exe")
        payload = scratch / "payload"
        subprocess.run(
            ["7z", "x", "-y", f"-o{payload}", str(installer)],
            check=True,
            timeout=180,
        )
        yield [str(payload / "podcast.exe")]
        return

    installer = one_bundle(bundle_dir, "*.dmg")
    mount = scratch / "dmg"
    mount.mkdir()
    subprocess.run(
        ["hdiutil", "attach", "-readonly", "-nobrowse", "-mountpoint", str(mount), str(installer)],
        check=True,
        timeout=180,
    )
    try:
        app = one_bundle(mount, "*.app")
        yield [str(app / "Contents/MacOS/sharecut-sidecar"), "--cli"]
    finally:
        subprocess.run(["hdiutil", "detach", str(mount)], check=True, timeout=60)


def smoke(bundle_kind: str, bundle_dir: Path, fixture: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="sharecut-packaged-cli-") as temp_dir:
        scratch = Path(temp_dir)
        project = scratch / "episode.sharecut"
        shutil.copyfile(fixture, project)
        with packaged_launcher(bundle_kind, bundle_dir, scratch) as command:
            subprocess.run(
                [*command, "info", "--project", str(project)],
                cwd=scratch,
                env={**os.environ, "PODCAST_CONFIG_DIR": str(scratch / "config")},
                check=True,
                timeout=60,
            )


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle_kind", choices=("app", "nsis"))
    parser.add_argument("bundle_dir", type=Path)
    parser.add_argument("fixture", type=Path)
    args = parser.parse_args()
    try:
        smoke(args.bundle_kind, args.bundle_dir, args.fixture)
    except (OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Packaged CLI smoke failed ({error}).\n")


if __name__ == "__main__":
    main()
