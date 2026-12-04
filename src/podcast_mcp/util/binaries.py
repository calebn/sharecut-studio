"""Select and validate a supported FFmpeg 9 executable pair.

Build-time source archive delivery belongs to scripts/build_ffmpeg.py and never
participates in application runtime pair selection.

Explicit commands win, followed by a declared desktop bundle, native Homebrew,
a complete PATH directory, and the existing source-use cache. Selection runs
bounded version probes and never downloads tools.
"""

from __future__ import annotations

import os
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Final, Literal

from podcast_mcp import settings
from podcast_mcp.config.defaults import bin_cache_dir
from podcast_mcp.util import host_platform
from podcast_mcp.util.bounded_cache import BoundedCache
from podcast_mcp.util.ffmpeg_policy import ffmpeg_policy
from podcast_mcp.util.process import IN_PROCESS_FFMPEG, IN_PROCESS_FFPROBE, TimeoutExpired, run

SelectionSource = Literal["explicit", "bundle", "homebrew", "path", "cache", "in_process"]
IN_PROCESS_SOURCE: Final = "in_process"
IN_PROCESS_LABEL = "in-process FFmpeg"


@dataclass(frozen=True)
class FFmpegPair:
    """An admitted pair with equal supported upstream releases."""

    ffmpeg: str
    ffprobe: str
    version: tuple[int, int, int]
    source: SelectionSource

    @property
    def is_in_process(self) -> bool:
        return self.source == IN_PROCESS_SOURCE

    def is_available(self) -> bool:
        if self.is_in_process:
            return in_process_problem() is None
        return all(shutil.which(command) is not None for command in (self.ffmpeg, self.ffprobe))


IN_PROCESS_VERSION = (0, 0, 0)
IN_PROCESS_BUILD_ID = "in-process:unlinked"
IN_PROCESS_NOT_LINKED = "ShareCut's in-process FFmpeg is not linked in this build."
IN_PROCESS_NOT_INSTALLED = (
    "ShareCut's in-process FFmpeg is linked but its backend is not installed."
)
IN_PROCESS_BAD_BUILD_ID = "ShareCut's in-process FFmpeg is linked but reports no valid build id."
IN_PROCESS_UNSUPPORTED_BUILD = (
    "ShareCut's in-process FFmpeg is linked but its build id names no supported FFmpeg release."
)
IN_PROCESS_PAIR = FFmpegPair(
    IN_PROCESS_FFMPEG, IN_PROCESS_FFPROBE, IN_PROCESS_VERSION, IN_PROCESS_SOURCE
)


def _in_process_linked() -> bool:
    from podcast_mcp.util import native_ffmpeg

    return native_ffmpeg.is_available()


def _in_process_installed() -> bool:
    from podcast_mcp.util import native_ffmpeg

    return native_ffmpeg.is_installed()


def _native_build_id() -> str:
    from podcast_mcp.util import native_ffmpeg

    return native_ffmpeg.build_id()


_ID_VERSION = re.compile(r"(\d+)\.(\d+)\.(\d+)(?!\d)")


def _id_version(build_id: str) -> tuple[int, int, int]:
    """The leading ``major.minor.patch`` of a build id, else ``(0, 0, 0)``."""
    found = _ID_VERSION.match(build_id)
    if found is None:
        return IN_PROCESS_VERSION
    major, minor, patch = found.groups()
    return int(major), int(minor), int(patch)


def in_process_identity() -> tuple[tuple[int, int, int], str]:
    """The linked core's version and build id from one native call, else the unlinked sentinels.

    A bad id raises, never falls back.
    """
    if not _in_process_linked():
        return IN_PROCESS_VERSION, IN_PROCESS_BUILD_ID
    build_id = _native_build_id()
    return _id_version(build_id), build_id


def in_process_build_id() -> str:
    """The linked core's build id, else the unlinked sentinel; a bad id raises, never falls back."""
    return in_process_identity()[1]


def in_process_version() -> tuple[int, int, int]:
    """The leading ``major.minor.patch`` of the linked core's build id, else ``(0, 0, 0)``."""
    return in_process_identity()[0]


def _supported_version(version: tuple[int, int, int]) -> bool:
    policy = ffmpeg_policy()
    return version[0] == policy["supported_major"] and version >= tuple(policy["minimum_version"])


def in_process_diagnosis() -> tuple[str | None, FFmpegVersionProblem | None]:
    """Return the in-process problem and any parsed version mismatch/unsupported detail.

    Performs one native check: unlinked, not installed, bad build id, or a build id whose
    leading version is not a supported FFmpeg release under ``contracts/ffmpeg-build.json``.
    Non-versioned or zero build ids leave the version problem as ``None``.
    """
    if not _in_process_linked():
        return IN_PROCESS_NOT_LINKED, None
    if not _in_process_installed():
        return IN_PROCESS_NOT_INSTALLED, None
    try:
        build_id = _native_build_id()
    except OSError:
        return IN_PROCESS_BAD_BUILD_ID, None
    version = _id_version(build_id)
    if not _supported_version(version):
        if version == IN_PROCESS_VERSION:
            return IN_PROCESS_UNSUPPORTED_BUILD, None
        return (
            IN_PROCESS_UNSUPPORTED_BUILD,
            FFmpegVersionProblem(
                IN_PROCESS_UNSUPPORTED_BUILD,
                "unsupported",
                {"ffmpeg": version, "ffprobe": None},
            ),
        )
    return None, None


def in_process_problem() -> str | None:
    """Why the in-process pair cannot run now, or ``None``.

    Not linked, not installed, a bad build id, or a build id whose leading version is not a
    supported FFmpeg release under ``contracts/ffmpeg-build.json``.
    """
    return in_process_diagnosis()[0]


class FFmpegPairResolutionError(RuntimeError):
    """A missing, invalid, or unsupported native executable pair."""


class FFmpegVersionProblem(FFmpegPairResolutionError):
    """A pair whose readable versions are wrong, carrying only parsed version tuples."""

    def __init__(
        self,
        message: str,
        kind: Literal["unsupported", "mismatch"],
        found: dict[str, tuple[int, int, int] | None],
    ) -> None:
        super().__init__(message)
        self.kind = kind
        self.found = found


_INSTALL_HINT = (
    "Install matching FFmpeg and FFprobe 9.0.2 or later 9.x, or build the pinned pair "
    "with `python scripts/build_ffmpeg.py --output <directory>` and set "
    "PODCAST_MCP_FFMPEG and PODCAST_MCP_FFPROBE to its bin executables."
)
_VERSION = re.compile(
    r"^(ffmpeg|ffprobe) version (\d+)\.(\d+)(?:\.(\d+))?"
    r"(?:-([A-Za-z0-9][A-Za-z0-9._+-]*))?(?:\s|$)"
)
_DEVELOPMENT_SUFFIX = re.compile(
    r"^(?:dev(?:elopment)?|alpha|beta|rc)(?:[._+-]|\d|$)|\d+-g[0-9a-f]+$",
    re.IGNORECASE,
)

_PAIR_CACHE: BoundedCache[tuple[object, ...], FFmpegPair] = BoundedCache(8)


def _path_identity(path: Path) -> tuple[object, ...]:
    absolute = path.absolute()
    try:
        stat = absolute.stat()
    except OSError:
        return (str(absolute), None)
    return (
        str(absolute.resolve()),
        stat.st_dev,
        stat.st_ino,
        stat.st_mode,
        stat.st_size,
        stat.st_mtime_ns,
        stat.st_ctime_ns,
    )


def _admission_cache_key(ffmpeg: str | None, ffprobe: str | None) -> tuple[object, ...]:
    path_value = settings.value("PATH", os.defpath)
    bundle = settings.raw("PODCAST_MCP_FFMPEG_BUNDLE")
    selectors = (
        ffmpeg,
        ffprobe,
        settings.raw("PODCAST_MCP_FFMPEG"),
        settings.raw("PODCAST_MCP_FFPROBE"),
        bundle,
        path_value,
        os.getcwd(),
        tuple(ffmpeg_policy()["minimum_version"]),
        ffmpeg_policy()["supported_major"],
        ffmpeg_policy()["version"],
    )
    directories = [Path(entry or os.curdir) for entry in path_value.split(os.pathsep)]
    if bundle:
        directories.insert(0, Path(bundle))
    native_pair = _native_homebrew_pair()
    if native_pair:
        directories.insert(0, Path(native_pair[0]).parent)
    directories.append(bin_cache_dir())

    identities: list[tuple[object, ...]] = []
    seen: set[str] = set()
    for directory in directories:
        absolute = directory.absolute()
        if str(absolute) in seen:
            continue
        seen.add(str(absolute))
        identities.append(("dir", *_path_identity(absolute)))
        for name in ("ffmpeg" + _exe_suffix(), "ffprobe" + _exe_suffix()):
            identities.append(("candidate", *_path_identity(absolute / name)))

    selected_ffmpeg = _explicit_value(ffmpeg, "PODCAST_MCP_FFMPEG")
    selected_ffprobe = _explicit_value(ffprobe, "PODCAST_MCP_FFPROBE")
    selected_commands = [selected_ffmpeg, selected_ffprobe]
    if selected_ffmpeg is not None and selected_ffprobe is None:
        resolved = shutil.which(selected_ffmpeg) or selected_ffmpeg
        selected_commands.append(
            str(Path(resolved).absolute().parent / ("ffprobe" + _exe_suffix()))
        )
    elif selected_ffprobe is not None and selected_ffmpeg is None:
        resolved = shutil.which(selected_ffprobe) or selected_ffprobe
        selected_commands.append(str(Path(resolved).absolute().parent / ("ffmpeg" + _exe_suffix())))
    for command in selected_commands:
        if command:
            resolved = shutil.which(command) or command
            identities.append(("selected", *_path_identity(Path(resolved))))
    return (*selectors, tuple(identities))


def _version(command: str, name: str) -> tuple[int, int, int]:
    try:
        result = run([command, "-version"], capture_output=True, text=True, timeout=10)
    except (OSError, TimeoutExpired) as exc:
        raise FFmpegPairResolutionError(f"Cannot run {command!r}: {exc}. {_INSTALL_HINT}") from exc
    match = _VERSION.match(result.stdout or "")
    if (
        result.returncode
        or match is None
        or match[1] != name
        or (match[5] is not None and _DEVELOPMENT_SUFFIX.match(match[5]))
    ):
        raise FFmpegPairResolutionError(
            f"{command!r} did not report a numeric {name} 9 release. {_INSTALL_HINT}"
        )
    version = (int(match[2]), int(match[3]), int(match[4] or 0))
    if not _supported_version(version):
        raise FFmpegVersionProblem(
            f"{command!r} reports unsupported {'.'.join(map(str, version))}. {_INSTALL_HINT}",
            "unsupported",
            {name: version},
        )
    return version


def _validate(ffmpeg: str, ffprobe: str, source: SelectionSource) -> FFmpegPair:
    ffmpeg = str(Path(shutil.which(ffmpeg) or ffmpeg).absolute())
    ffprobe = str(Path(shutil.which(ffprobe) or ffprobe).absolute())
    version: tuple[int, int, int] | None = None
    ffmpeg_problem: FFmpegVersionProblem | None = None
    try:
        version = _version(ffmpeg, "ffmpeg")
    except FFmpegVersionProblem as exc:
        ffmpeg_problem = exc
    try:
        probe_version = _version(ffprobe, "ffprobe")
    except FFmpegVersionProblem as exc:
        if ffmpeg_problem is None:
            raise
        raise FFmpegVersionProblem(
            f"{ffmpeg_problem} {exc}", "unsupported", {**ffmpeg_problem.found, **exc.found}
        ) from exc
    except FFmpegPairResolutionError as exc:
        if ffmpeg_problem is None:
            raise
        raise ffmpeg_problem from exc
    if ffmpeg_problem is not None:
        raise ffmpeg_problem
    if version != probe_version:
        raise FFmpegVersionProblem(
            f"FFmpeg and FFprobe releases must match: {ffmpeg!r} reports {version}, "
            f"{ffprobe!r} reports {probe_version}. {_INSTALL_HINT}",
            "mismatch",
            {"ffmpeg": version, "ffprobe": probe_version},
        )
    return FFmpegPair(
        str(Path(shutil.which(ffmpeg) or ffmpeg).absolute()),
        str(Path(shutil.which(ffprobe) or ffprobe).absolute()),
        version,
        source,
    )


def _exe_suffix() -> str:
    return host_platform.current().executable_suffix


def _pair_in(directory: Path) -> tuple[str, str] | None:
    directory = directory.absolute()
    commands = tuple(directory / f"{name}{_exe_suffix()}" for name in ("ffmpeg", "ffprobe"))
    try:
        if all(path.is_file() and os.access(path, os.X_OK) for path in commands):
            return str(commands[0]), str(commands[1])
    except OSError:
        return None
    return None


def _native_homebrew_pair() -> tuple[str, str] | None:
    if not host_platform.current().homebrew_ffmpeg:
        return None
    prefix = {"arm64": Path("/opt/homebrew"), "x86_64": Path("/usr/local")}.get(
        host_platform.machine()
    )
    return _pair_in(prefix / "opt" / "ffmpeg" / "bin") if prefix else None


def _automatic_candidates() -> Iterator[tuple[tuple[str, str] | None, SelectionSource]]:
    yield _native_homebrew_pair(), "homebrew"
    for entry in settings.value("PATH", os.defpath).split(os.pathsep):
        yield _pair_in(Path(entry or os.curdir)), "path"
    yield _pair_in(bin_cache_dir()), "cache"


def _automatic_pair() -> FFmpegPair:
    failures: list[str] = []
    first_problem: FFmpegVersionProblem | None = None
    for commands, source in _automatic_candidates():
        if commands is not None:
            try:
                return _validate(*commands, source)
            except FFmpegPairResolutionError as exc:
                failures.append(str(exc))
                if first_problem is None and isinstance(exc, FFmpegVersionProblem):
                    first_problem = exc
    detail = " ".join(failures) or "FFmpeg and FFprobe were not found as an executable pair."
    message = f"{detail} {_INSTALL_HINT}"
    if first_problem is not None:
        raise FFmpegVersionProblem(message, first_problem.kind, first_problem.found)
    raise FFmpegPairResolutionError(message)


def _explicit_value(value: str | None, variable: str) -> str | None:
    return value if value is not None else settings.raw(variable) or None


def _executable_sibling(command: str, sibling: str) -> str:
    resolved = shutil.which(command)
    if resolved:
        candidate = Path(resolved).absolute().parent / f"{sibling}{_exe_suffix()}"
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return str(candidate)
    raise FFmpegPairResolutionError(
        f"{command!r} has no executable {sibling} sibling. Supply both explicit commands. "
        f"{_INSTALL_HINT}"
    )


def _resolve_ffmpeg_pair_uncached(ffmpeg: str | None, ffprobe: str | None) -> FFmpegPair:
    """Admit a complete supported pair without mixing partial installations."""
    selected_ffmpeg = _explicit_value(ffmpeg, "PODCAST_MCP_FFMPEG")
    selected_ffprobe = _explicit_value(ffprobe, "PODCAST_MCP_FFPROBE")
    if selected_ffmpeg is not None or selected_ffprobe is not None:
        if selected_ffmpeg is None:
            selected_ffmpeg = _executable_sibling(selected_ffprobe or "", "ffmpeg")
        if selected_ffprobe is None:
            selected_ffprobe = _executable_sibling(selected_ffmpeg, "ffprobe")
        return _validate(selected_ffmpeg, selected_ffprobe, "explicit")
    if bundle := settings.raw("PODCAST_MCP_FFMPEG_BUNDLE"):
        commands = _pair_in(Path(bundle))
        if commands is None:
            raise FFmpegPairResolutionError(
                f"Declared FFmpeg bundle {bundle!r} is incomplete or not executable. "
                "Reinstall ShareCut Studio or supply a supported explicit pair."
            )
        try:
            pair = _validate(*commands, "bundle")
            if pair.version != tuple(map(int, ffmpeg_policy()["version"].split("."))):
                raise FFmpegPairResolutionError("bundle must report the exact pinned release")
            return pair
        except FFmpegPairResolutionError as exc:
            raise FFmpegPairResolutionError(f"Invalid FFmpeg bundle {bundle!r}: {exc}") from exc
    return _automatic_pair()


def resolve_ffmpeg_pair(
    ffmpeg: str | None = None,
    ffprobe: str | None = None,
    *,
    force_refresh: bool = False,
) -> FFmpegPair:
    if host_platform.current().media_tools == "unavailable":
        raise FFmpegPairResolutionError(host_platform.MEDIA_UNAVAILABLE)
    if host_platform.current().media_tools == "in_process":
        return IN_PROCESS_PAIR
    with _PAIR_CACHE.lock:
        key = _admission_cache_key(ffmpeg, ffprobe)
        if not force_refresh:
            cached = _PAIR_CACHE.get(key)
            if cached is not None:
                return cached
        pair = _resolve_ffmpeg_pair_uncached(ffmpeg, ffprobe)
        _PAIR_CACHE.put(key, pair)
        return pair


def resolve_ffmpeg() -> str:
    """Return FFmpeg from the validated pair."""
    return resolve_ffmpeg_pair().ffmpeg


def resolve_ffprobe() -> str:
    """Return FFprobe from the validated pair."""
    return resolve_ffmpeg_pair().ffprobe
