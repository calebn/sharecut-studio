#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import sys
import tarfile
import tempfile
from collections.abc import Sequence
from pathlib import Path
from typing import Any

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from scripts.ffmpeg_payload import _run, _target, payload_sources, prove_payload

from podcast_mcp.util.atomic_file import publish_completed_file
from podcast_mcp.util.ffmpeg_policy import ffmpeg_policy
from podcast_mcp.util.hashing import sha256_file

ROOT = Path(__file__).resolve().parents[1]
#: What this script and ffmpeg_payload.py need from the app, so that a payload can build itself again.
REBUILD_FILES = (
    "scripts/build_ffmpeg.py",
    "scripts/ffmpeg_payload.py",
    "contracts/ffmpeg-build.json",
    "src/podcast_mcp/settings.py",
    "src/podcast_mcp/util/atomic_file.py",
    "src/podcast_mcp/util/contracts.py",
    "src/podcast_mcp/util/ffmpeg_policy.py",
    "src/podcast_mcp/util/hashing.py",
    "src/podcast_mcp/util/host_platform.py",
    "src/podcast_mcp/util/owner_cdn.py",
    "src/podcast_mcp/fonts/video/Inter-Bold.otf",
)


def verify_archive(archive: Path, expected: str) -> None:
    actual = sha256_file(archive)
    if actual != expected:
        raise ValueError(f"sha256 mismatch for {archive.name}: expected {expected}, got {actual}")


def _download(source: dict[str, str], destination: Path) -> None:
    """Fetch ``source`` from its pinned URL, then from the host's archive of old releases.

    zlib.net moves a release into ``fossils/`` when the next one ships. The pinned URL stays as it
    is because the whole recipe keys the playback proxy caches and is compared with the recipe in
    each published archive: editing it would make every project encode its proxies again and make
    ``ffmpeg_payload.py`` refuse the archives.
    """
    urls = [source["url"]]
    if source["url"].startswith("https://zlib.net/"):
        urls.append("https://zlib.net/fossils/" + source["archive"])
    for url in urls:
        try:
            _run(
                [
                    "curl",
                    "--fail",
                    "--location",
                    "--proto",
                    "=https",
                    "--proto-redir",
                    "=https",
                    "--max-time",
                    "120",
                    "--retry",
                    "2",
                    "--max-filesize",
                    "104857600",
                    "--output",
                    str(destination),
                    url,
                ],
                timeout=400,
            )
            return
        except RuntimeError:
            if url == urls[-1]:
                raise


def _prepare_sources(directory: Path, *, download: bool) -> dict[str, Path]:
    sources = ffmpeg_policy()["sources"]
    if download:
        directory.mkdir(parents=True, exist_ok=True)
    archives = {}
    for name, source in sources.items():
        filename = source["archive"]
        if Path(filename).name != filename or filename in {".", ".."} or "\\" in filename:
            raise ValueError(f"unsafe source archive name {filename!r}")
        archive = directory / filename
        if not archive.is_file() and download:
            with tempfile.NamedTemporaryFile(
                prefix=f".{filename}-", dir=directory, delete=False
            ) as handle:
                partial = Path(handle.name)
            try:
                _download(source, partial)
                verify_archive(partial, source["sha256"])
                publish_completed_file(partial, archive)
            finally:
                partial.unlink(missing_ok=True)
        verify_archive(archive, source["sha256"])
        archives[name] = archive
    return archives


def safe_extract(archive: Path, destination: Path, only: Sequence[str] = ()) -> None:
    """Unpack *archive*, or its top regular files and what is under *only* in its one folder."""
    destination.mkdir(parents=True, exist_ok=True)
    root = destination.resolve()
    with tarfile.open(archive) as handle:
        members = [
            member
            for member in handle.getmembers()
            if not only
            or (inside := member.name.partition("/")[2]) == ""
            or ("/" not in inside and member.isfile())
            or inside.startswith(tuple(only))
        ]
        if sum(member.size for member in members) > 1024 * 1024 * 1024:
            raise ValueError("source archive exceeds extraction limit")
        for member in members:
            path = (root / member.name).resolve()
            if not path.is_relative_to(root) or not (member.isfile() or member.isdir()):
                raise ValueError(f"unsafe source archive member {member.name!r}")
        for member in members:
            path = root / member.name
            if member.isdir():
                path.mkdir(parents=True, exist_ok=True)
            else:
                path.parent.mkdir(parents=True, exist_ok=True)
                source = handle.extractfile(member)
                if source is None:
                    raise ValueError(f"unreadable source archive member {member.name!r}")
                with source, path.open("wb") as output:
                    shutil.copyfileobj(source, output, length=1024 * 1024)
                path.chmod(member.mode & 0o755)
                os.utime(path, (member.mtime, member.mtime))


def _record_producer_integrity(directory: Path) -> None:
    path = directory / "manifest.json"
    manifest = json.loads(path.read_text())
    manifest["files"] = {
        file.relative_to(directory).as_posix(): sha256_file(file)
        for file in sorted(directory.rglob("*"))
        if file.is_file() and file != path
    }
    path.write_text(json.dumps(manifest, indent=2) + "\n")


def verify_payload(directory: Path, *, target: str | None = None) -> dict[str, Any]:
    policy = ffmpeg_policy()
    manifest = json.loads((directory / "manifest.json").read_text())
    contract_digest = sha256_file(ROOT / "contracts/ffmpeg-build.json")
    if (
        manifest["contract_sha256"] != contract_digest
        or manifest["target"] != (target or _target())
        or manifest["version"] != policy["version"]
        or manifest["builder_sha256"] != sha256_file(Path(__file__))
    ):
        raise ValueError("payload target, recipe, or release differs from the build policy")
    for relative, expected in manifest["files"].items():
        file = (directory / relative).resolve()
        if not file.is_relative_to(directory.resolve()) or not file.is_file():
            raise ValueError(f"payload file is missing or unsafe: {relative}")
        verify_archive(file, expected)
    for source in payload_sources(policy).values():
        verify_archive(directory / "sources" / source["archive"], source["sha256"])
    for name in policy["sources"]:
        if not (directory / "notices" / name).is_dir():
            raise ValueError(f"missing {name} notices")
    prove_payload(directory, target or _target())
    return manifest


def _install_harfbuzz(source: Path, prefix: Path, environment: dict[str, str]) -> str:
    """Compile HarfBuzz from its one-file source, so the build needs neither Meson nor libstdc++."""
    flags = [*ffmpeg_policy()["harfbuzz_cxxflags"]]
    if platform.system() != "Windows":
        flags.append("-DHAVE_PTHREAD=1")
    headers, packages = prefix / "include/harfbuzz", prefix / "lib/pkgconfig"
    headers.mkdir(parents=True)
    packages.mkdir(parents=True, exist_ok=True)
    log = _run(
        ["c++", *flags, "-c", "src/harfbuzz.cc", "-o", "harfbuzz.o"],
        cwd=source,
        env=environment,
        timeout=1800,
    )
    library = (prefix / "lib/libharfbuzz.a").as_posix()
    log += _run(["ar", "rcs", library, "harfbuzz.o"], cwd=source, env=environment)
    for header in sorted((source / "src").glob("hb*.h")):
        shutil.copy2(header, headers / header.name)
    version = source.name.removeprefix("harfbuzz-")
    (packages / "harfbuzz.pc").write_text(
        f"prefix={prefix.as_posix()}\n"
        "Name: harfbuzz\n"
        "Description: HarfBuzz text shaping library\n"
        f"Version: {version}\n"
        "Libs: -L${prefix}/lib -lharfbuzz\n"
        "Libs.private: -lm\n"
        "Cflags: -I${prefix}/include/harfbuzz\n"
    )
    return log


def build_payload(
    directory: Path,
    *,
    source_cache: Path | None = None,
    source_archives: Path | None = None,
    target: str | None = None,
    jobs: int = 2,
) -> dict[str, Any]:
    target = target or _target()
    if target != _target():
        raise ValueError(f"native builder target {target} differs from host {_target()}")
    policy = ffmpeg_policy()
    if source_cache is not None and source_archives is not None:
        raise ValueError("choose source cache or supplied source archives")
    archives = _prepare_sources(
        source_archives
        if source_archives is not None
        else source_cache or directory.with_name(directory.name + "-sources"),
        download=source_archives is None,
    )
    (directory / "sources").mkdir()
    (directory / "notices").mkdir()
    (directory / "bin").mkdir()
    with tempfile.TemporaryDirectory(prefix="ffmpeg-native-") as temp:
        work = Path(temp)
        environment = os.environ.copy()
        prefix = work / "prefix"
        environment.update(PKG_CONFIG_PATH="", PKG_CONFIG_LIBDIR=str(prefix / "lib/pkgconfig"))
        if platform.system() == "Darwin":
            environment["MACOSX_DEPLOYMENT_TARGET"] = policy["macos_deployment_target"]
        logs: dict[str, str] = {}
        for name, source in payload_sources(policy).items():
            archive = directory / "sources" / source["archive"]
            shutil.copy2(archives[name], archive)
            verify_archive(archive, source["sha256"])
            archives[name] = archive
        for name, source in policy["sources"].items():
            safe_extract(archives[name], work, source.get("only", ()))
            source_dir = work / source["directory"]
            notices = directory / "notices" / name
            notices.mkdir()
            for file in source_dir.iterdir():
                if file.is_file() and (
                    file.name.startswith("COPYING")
                    or file.name in {"LICENSE", "LICENSE.md", "LICENSE.TXT", "README"}
                ):
                    shutil.copy2(file, notices / file.name)
            for relative in source.get("notices", ()):
                shutil.copy2(source_dir / relative, notices / Path(relative).name)

        def configure_and_install(*names: str) -> None:
            for name in names:
                source = work / policy["sources"][name]["directory"]
                flags = [*policy[f"{name}_configure"], f"--prefix={prefix.as_posix()}"]
                variables = policy.get(f"{name}_make", [])
                logs[f"{name}-configure"] = _run(
                    ["sh", "configure", *flags], cwd=source, env=environment, timeout=600
                )
                logs[f"{name}-build"] = _run(
                    ["make", f"-j{min(max(jobs, 1), 8)}", *variables],
                    cwd=source,
                    env=environment,
                    timeout=1800,
                )
                logs[f"{name}-install"] = _run(
                    ["make", *variables, "install"], cwd=source, env=environment, timeout=300
                )

        configure_and_install("lame", "zlib", "opus", "freetype", "fribidi")
        logs["harfbuzz-build"] = _install_harfbuzz(
            work / policy["sources"]["harfbuzz"]["directory"], prefix, environment
        )
        configure_and_install("libass")
        logs["nv_codec_headers-install"] = _run(
            ["make", f"PREFIX={prefix.as_posix()}", "install"],
            cwd=work / policy["sources"]["nv_codec_headers"]["directory"],
            env=environment,
        )
        ffmpeg = work / policy["sources"]["ffmpeg"]["directory"]
        flags = [
            *policy["ffmpeg_configure"],
            *policy["desktop_ffmpeg_configure"][platform.system()],
            f"--extra-cflags=-I{(prefix / 'include').as_posix()}",
            f"--extra-ldflags=-L{(prefix / 'lib').as_posix()}",
            f"--prefix={prefix.as_posix()}",
        ]
        if platform.system() == "Windows":
            flags.extend(["--target-os=mingw32", "--extra-ldexeflags=-static -static-libgcc"])
        elif platform.system() == "Linux":
            flags.append("--extra-ldexeflags=-static-libgcc")
        logs["ffmpeg-configure"] = _run(
            ["sh", "configure", *flags], cwd=ffmpeg, env=environment, timeout=300
        )
        config = (ffmpeg / "config.h").read_text()
        if "#define CONFIG_GPL 0" not in config or "#define CONFIG_NONFREE 0" not in config:
            raise ValueError("build enabled GPL or nonfree")
        suffix = ".exe" if platform.system() == "Windows" else ""
        programs = [name + suffix for name in ("ffmpeg", "ffprobe")]
        logs["ffmpeg-build"] = _run(
            ["make", f"-j{min(max(jobs, 1), 8)}", *programs],
            cwd=ffmpeg,
            env=environment,
            timeout=3600,
        )
        for name in programs:
            shutil.copy2(ffmpeg / name, directory / "bin" / name)
        rebuild = directory / "rebuild"
        rebuild.mkdir()
        for relative in REBUILD_FILES:
            copy = rebuild / relative
            copy.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(ROOT / relative, copy)
        for package in ("podcast_mcp", "podcast_mcp/util"):
            (rebuild / "src" / package / "__init__.py").write_text("")
        for name, text in logs.items():
            (rebuild / f"{name}.log").write_text(text)
        (rebuild / "config.h").write_text(config)
        manifest = {
            "version": policy["version"],
            "target": target,
            "contract_sha256": sha256_file(ROOT / "contracts/ffmpeg-build.json"),
            "builder_sha256": sha256_file(Path(__file__)),
            "os": platform.platform(),
            "compiler": _run(["cc", "--version"]),
            "files": {},
        }
        (directory / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        _record_producer_integrity(directory)
    return manifest


def pack_payload(directory: Path, archive: Path) -> dict[str, str]:
    """Pack a built payload as the importer takes it. Returns its two hashes for the catalog."""
    with tarfile.open(archive, "x:xz") as handle:
        for file in sorted(directory.rglob("*")):
            if file.is_file():
                handle.add(file, arcname=file.relative_to(directory).as_posix())
    return {
        "sha256": sha256_file(archive),
        "manifest_sha256": sha256_file(directory / "manifest.json"),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Produce a new native FFmpeg dependency payload")
    parser.add_argument("--output", type=Path, required=True)
    sources = parser.add_mutually_exclusive_group()
    sources.add_argument("--source-cache", type=Path)
    sources.add_argument("--source-archives", type=Path)
    parser.add_argument("--target")
    parser.add_argument("--jobs", type=int, default=2)
    parser.add_argument(
        "--pack", type=Path, help="also pack it as this new .tar.xz and print its catalog hashes"
    )
    args = parser.parse_args(argv)
    output = args.output.absolute()
    if args.pack is not None and (args.pack.exists() or not args.pack.parent.is_dir()):
        parser.error("--pack needs a new file in a folder that exists")
    output.mkdir(parents=True)
    build_payload(
        output,
        source_cache=args.source_cache,
        source_archives=args.source_archives,
        target=args.target,
        jobs=args.jobs,
    )
    verify_payload(output, target=args.target)
    print(f"Produced FFmpeg {ffmpeg_policy()['version']} payload at {output}")
    if args.pack is not None:
        hashes = pack_payload(output, args.pack)
        print(json.dumps({args.target or _target(): hashes}, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
