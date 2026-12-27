#!/usr/bin/env python3
"""Run the native CLI from a macOS DMG or a Windows NSIS installer."""

from __future__ import annotations

import argparse
import json
import os
import platform
import subprocess
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

SEED_WORDS = ("packaged", "words")
KERNELS_COMPILED = "[ok] de-bleed kernels: compiled"
KERNELS_APPLE_SILICON = (
    "[ok] de-bleed kernels: compiled; Wiener sums on numpy (expected on Apple Silicon)"
)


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


def check_project_with_words(command: list[str], scratch: Path) -> None:
    """Have the CLI create a project, save words in it, and read them back.

    Words live in ``objects/`` beside the project file, so each step is its own process.
    """
    workspace = scratch / "project"
    project = str(workspace / "episode.sharecut")
    words = [{"text": text, "start": i, "end": i + 0.5} for i, text in enumerate(SEED_WORDS)]
    seed = scratch / "seed.json"
    seed.write_text(
        json.dumps({"per_track": [{"track_id": "host", "words": words}]}), encoding="utf-8"
    )

    def cli(*args: str) -> str:
        return subprocess.run(
            [*command, *args],
            cwd=scratch,
            env={**os.environ, "PODCAST_CONFIG_DIR": str(scratch / "config")},
            check=True,
            timeout=60,
            stdout=subprocess.PIPE,
            encoding="utf-8",
        ).stdout

    cli("episode", "init", "--dir", str(workspace))
    cli("fixture", "seed-transcript", "--project", project, "--from", str(seed))
    info = json.loads(cli("info", "--project", project, "--json"))
    read_back = [
        word["text"]
        for transcript in info["transcript_data"]["per_track"]
        for word in transcript["words"]
    ]
    if read_back != list(SEED_WORDS) or not any((workspace / "objects").glob("*")):
        raise ValueError(f"the project did not keep its words: read {read_back}")


def check_kernels(command: list[str], scratch: Path) -> None:
    doctor = subprocess.run(
        [*command, "doctor"],
        cwd=scratch,
        env={**os.environ, "PODCAST_CONFIG_DIR": str(scratch / "config")},
        check=False,
        timeout=180,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        encoding="utf-8",
        errors="replace",
    )
    apple_silicon = platform.system() == "Darwin" and platform.machine() == "arm64"
    accepted = {KERNELS_COMPILED} | ({KERNELS_APPLE_SILICON} if apple_silicon else set())
    if accepted.isdisjoint(doctor.stdout.splitlines()):
        raise ValueError(f"the de-bleed kernels are not in use:\n{doctor.stdout}")


def smoke(bundle_kind: str, bundle_dir: Path) -> None:
    with tempfile.TemporaryDirectory(prefix="sharecut-packaged-cli-") as temp_dir:
        scratch = Path(temp_dir).resolve()
        with packaged_launcher(bundle_kind, bundle_dir, scratch) as command:
            check_project_with_words(command, scratch)
            check_kernels(command, scratch)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("bundle_kind", choices=("app", "nsis"))
    parser.add_argument("bundle_dir", type=Path)
    parser.add_argument(
        "fixture",
        type=Path,
        help="Unused: the release workflow still passes a project file, which cannot open alone",
    )
    args = parser.parse_args()
    try:
        smoke(args.bundle_kind, args.bundle_dir)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        parser.exit(1, f"Packaged CLI smoke failed ({error}).\n")


if __name__ == "__main__":
    main()
