#!/usr/bin/env python3
"""Run the native launcher from a built macOS app or Windows NSIS payload."""

from __future__ import annotations

import argparse
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
BUNDLE_DIR = ROOT / "gui/desktop/src-tauri/target/release/bundle"
FIXTURE = ROOT / "tests/fixtures/aligned_dialogue/episode.sharecut"


def one_bundle(bundle_dir: Path, pattern: str) -> Path:
    matches = sorted(bundle_dir.glob(pattern))
    if len(matches) != 1:
        raise FileNotFoundError(
            f"Expected exactly one {pattern} in {bundle_dir}, found {len(matches)}"
        )
    return matches[0]


def smoke(bundle_kind: str, bundle_dir: Path, fixture: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="sharecut-packaged-cli-") as temp_dir:
        scratch = Path(temp_dir)
        project = scratch / "episode.sharecut"
        shutil.copyfile(fixture, project)
        if bundle_kind == "app":
            app = one_bundle(bundle_dir, "macos/*.app")
            command = [str(app / "Contents/MacOS/sharecut-sidecar"), "--cli"]
        else:
            installer = one_bundle(bundle_dir, "nsis/*-setup.exe")
            payload = scratch / "payload"
            subprocess.run(
                ["7z", "x", "-y", f"-o{payload}", str(installer)],
                check=True,
                timeout=180,
            )
            command = [str(payload / "podcast.exe")]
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
    args = parser.parse_args()
    try:
        smoke(args.bundle_kind, BUNDLE_DIR, FIXTURE)
    except (OSError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Packaged CLI smoke failed ({error}).\n")


if __name__ == "__main__":
    main()
