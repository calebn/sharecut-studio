"""Hatch build hook: ships the ShareCut Studio web build and, on request, compiled kernels.

A static ``force-include`` of the web build fails every build in a tree without
``npm run build``, so the hook adds it only when ``index.html`` is there. Paths
come from ``[tool.hatch.build.hooks.custom]`` in ``pyproject.toml``.

``PODCAST_BUILD_KERNELS=1`` also compiles ``_debleed_ckernels`` (one ``abi3`` binary), and
any failure then fails the build. Without it the wheel stays pure Python.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Any

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

KERNELS_ENV = "PODCAST_BUILD_KERNELS"
_KERNELS_PACKAGE = "podcast_mcp/engines"
_KERNELS_MODULE = "_debleed_ckernels"


def _kernels_requested() -> bool:
    return os.environ.get(KERNELS_ENV) == "1"


def _platform_tag() -> str:
    """The platform part of the kernel wheel's tag."""
    from packaging.tags import platform_tags

    tag = next(iter(platform_tags()))
    if sys.platform == "darwin":
        # The compiler follows ARCHFLAGS and MACOSX_DEPLOYMENT_TARGET, so the tag does too.
        from hatchling.builders.macos import process_macos_plat_tag

        tag = process_macos_plat_tag(tag, compat=False)
    return tag


def _compile_args(msvc: bool) -> list[str]:
    """No fused multiply-add, no fast math and no -march: the kernels must return numpy's bytes.

    These follow the user's CFLAGS on the command line, so they also undo what those turn on.
    """
    if msvc:
        return ["/O2", "/fp:precise"]
    return [
        "-O3",
        "-fno-fast-math",
        "-fno-finite-math-only",
        "-fno-unsafe-math-optimizations",
        "-fsigned-zeros",
        "-ffp-contract=off",  # after -fno-fast-math, which resets it on some compilers
    ]


def _link_args(msvc: bool) -> list[str]:
    """The user's CFLAGS reach the link line too, so fast math is turned off there as well.

    With fast math on the link line, clang, and gcc before 13, add start-up code to a shared
    library that flushes denormals to zero for the whole process as soon as the module loads.
    """
    return [] if msvc else ["-O3", "-fno-fast-math", "-fno-unsafe-math-optimizations"]


def _compile_kernels(root: Path, work: Path) -> Path:
    """Compile the extension under *work* and return the binary."""
    from setuptools import Distribution, Extension
    from setuptools.command.build_ext import build_ext

    class StrictFloatBuild(build_ext):
        def build_extensions(self) -> None:
            msvc = self.compiler.compiler_type == "msvc"
            for extension in self.extensions:
                extension.extra_compile_args = _compile_args(msvc)
                extension.extra_link_args = _link_args(msvc)
            super().build_extensions()

    name = f"{_KERNELS_PACKAGE.replace('/', '.')}.{_KERNELS_MODULE}"
    extension = Extension(
        name,
        [str(root / "src" / _KERNELS_PACKAGE / f"{_KERNELS_MODULE}.c")],
        define_macros=[("Py_LIMITED_API", "0x030B0000")],
        py_limited_api=True,
    )
    command = StrictFloatBuild(Distribution({"name": "kernels", "ext_modules": [extension]}))
    command.build_lib = str(work / "lib")
    command.build_temp = str(work / "temp")
    command.ensure_finalized()
    command.run()
    return Path(command.get_ext_fullpath(name))


class SharecutBuildHook(BuildHookInterface):
    _work: str | None = None

    def dependencies(self) -> list[str]:
        return ["setuptools==81.0.0"] if _kernels_requested() else []

    def initialize(self, version: str, build_data: dict[str, Any]) -> None:
        if self.target_name == "wheel" and _kernels_requested():
            self._add_kernels(version, build_data)
        # Editable installs import from src/ and serve the live checkout build.
        if version == "editable":
            return
        dist = Path(self.root) / self.config["web-dist"]
        if not (dist / "index.html").is_file():
            return
        # The sdist keeps the checkout layout so a wheel built from it finds the build too.
        target = self.config["wheel-web-dist" if self.target_name == "wheel" else "web-dist"]
        build_data["force_include"][str(dist)] = target

    def _add_kernels(self, version: str, build_data: dict[str, Any]) -> None:
        self._work = tempfile.mkdtemp(prefix="sharecut-kernels-")
        try:
            self._ship_kernels(Path(self._work), version, build_data)
        except BaseException:
            # hatchling does not call finalize when initialize raises.
            shutil.rmtree(self._work, ignore_errors=True)
            raise

    def _ship_kernels(self, work: Path, version: str, build_data: dict[str, Any]) -> None:
        binary = _compile_kernels(Path(self.root), work)
        if version == "editable":
            target = Path(self.root) / "src" / _KERNELS_PACKAGE / binary.name
            target.unlink(missing_ok=True)
            shutil.copy(binary, target)
            return
        build_data["force_include"][str(binary)] = f"{_KERNELS_PACKAGE}/{binary.name}"
        build_data["pure_python"] = False
        build_data["tag"] = f"cp311-abi3-{_platform_tag()}"

    def finalize(self, version: str, build_data: dict[str, Any], artifact_path: str) -> None:
        if self._work:
            shutil.rmtree(self._work, ignore_errors=True)
