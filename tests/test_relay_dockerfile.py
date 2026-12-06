"""Regression coverage for the self-contained relay container image."""

from __future__ import annotations

import ast
import os
import re
import shutil
import subprocess
import sys
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
RELAY_PACKAGE = ROOT / "src" / "podcast_relay"
DOCKERFILE = ROOT / "deploy" / "relay" / "Dockerfile"


def _copied_source_paths() -> set[Path]:
    """Return repository paths copied into the relay image by its Dockerfile."""
    copied: set[Path] = set()
    for line in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) != 3 or parts[0] != "COPY" or not parts[1].startswith("src/"):
            continue
        source = ROOT / parts[1].rstrip("/")
        if parts[1].endswith("/"):
            copied.update(path for path in source.rglob("*.py"))
        else:
            copied.add(source)
    return copied


def _copy_relay_image_sources(image_root: Path) -> None:
    """Recreate Dockerfile source COPY instructions in a temporary image root."""
    for line in DOCKERFILE.read_text(encoding="utf-8").splitlines():
        parts = line.split()
        if len(parts) != 3 or parts[0] != "COPY" or not parts[1].startswith("src/"):
            continue
        source = ROOT / parts[1].rstrip("/")
        destination = image_root / parts[2]
        if parts[1].endswith("/"):
            shutil.copytree(source, destination)
        else:
            destination.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, destination)


def _relay_podcast_mcp_imports() -> set[Path]:
    """Return source modules imported directly by the relay package."""
    imports: set[Path] = set()
    for path in RELAY_PACKAGE.rglob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.ImportFrom) or not node.module:
                continue
            if not node.module.startswith("podcast_mcp."):
                continue
            module_path = ROOT / "src" / (node.module.replace(".", "/") + ".py")
            assert module_path.is_file(), f"{path.relative_to(ROOT)} imports missing {node.module}"
            imports.add(module_path)
    return imports


def test_relay_dockerfile_copies_every_direct_podcast_mcp_dependency() -> None:
    """The minimal image must still import ``python -m podcast_relay.app``."""
    copied = _copied_source_paths()
    missing = sorted(path.relative_to(ROOT) for path in _relay_podcast_mcp_imports() - copied)
    assert not missing, "relay Dockerfile omits locally imported modules:\n" + "\n".join(
        str(path) for path in missing
    )


def test_relay_image_sources_import_the_entrypoint(tmp_path: Path) -> None:
    """Catch missing transitive local imports without requiring a Docker daemon."""
    _copy_relay_image_sources(tmp_path)
    env = os.environ | {"PYTHONPATH": str(tmp_path)}
    result = subprocess.run(
        [sys.executable, "-c", "import podcast_relay.app"],
        cwd=tmp_path,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )
    assert result.returncode == 0, result.stderr


_PIP_IMPLIED = {
    "fastapi": {"fastapi", "starlette", "pydantic", "anyio", "typing_extensions"},
    "uvicorn": {"uvicorn", "h11", "click"},
}


_PIP_SPEC_RE = re.compile(r"^(?P<name>[A-Za-z0-9._-]+)(?:\[[^\]]+\])?(?P<spec>.*)$")
_EXACT_PIN_RE = re.compile(r"^==([A-Za-z0-9.+!_-]+)$")


def _normalize_package_name(name: str) -> str:
    return re.sub(r"[-_.]+", "-", name).lower()


def _dockerfile_pip_specs() -> list[tuple[str, str]]:
    """Return ``(package_name, version_specifier)`` tuples from the Dockerfile pip block."""
    text = DOCKERFILE.read_text(encoding="utf-8")
    block = text.split("pip install", 1)[1].split("\n\n", 1)[0]
    specs: list[tuple[str, str]] = []
    for raw_token in block.replace("\\", " ").split():
        token = raw_token.strip('"')
        if not token or token.startswith("-"):
            continue
        match = _PIP_SPEC_RE.fullmatch(token)
        assert match is not None, f"Unparseable pip requirement in relay Dockerfile: {token!r}"
        specs.append((match.group("name"), match.group("spec")))
    assert specs, "Expected at least one pip requirement in relay Dockerfile"
    return specs


def _installed_import_names() -> set[str]:
    names: set[str] = set()
    for package, _spec in _dockerfile_pip_specs():
        pkg = package.lower()
        names |= _PIP_IMPLIED.get(pkg, {pkg})
    return names


def _top_level_third_party_imports(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.parse(path.read_text(encoding="utf-8")).body:
        if isinstance(node, ast.Import):
            names.update(alias.name.split(".")[0] for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.level == 0 and node.module:
            names.add(node.module.split(".")[0])
    return {
        name
        for name in names
        if name not in sys.stdlib_module_names
        and name not in {"podcast_mcp", "podcast_relay", "__future__"}
    }


def test_relay_dockerfile_installs_every_third_party_import_of_the_copied_sources() -> None:
    """The dev venv hides missing pip deps, so compare module-level imports to the pip line."""
    installed = _installed_import_names()
    missing = {
        f"{path.relative_to(ROOT)}: {name}"
        for path in _copied_source_paths()
        for name in _top_level_third_party_imports(path)
        if name not in installed
    }
    assert not missing, "relay image pip install omits:\n" + "\n".join(sorted(missing))


def test_relay_dockerfile_pins_dependencies_to_uv_lock() -> None:
    """Every package installed in the relay image must match its exact uv.lock pin."""
    lock_data = tomllib.loads((ROOT / "uv.lock").read_text(encoding="utf-8"))
    locked_versions: dict[str, set[str]] = {}
    for pkg in lock_data.get("package", []):
        if (
            isinstance(pkg, dict)
            and isinstance(pkg.get("name"), str)
            and isinstance(pkg.get("version"), str)
        ):
            locked_versions.setdefault(_normalize_package_name(pkg["name"]), set()).add(
                pkg["version"]
            )

    drifted: list[str] = []
    for package, spec in _dockerfile_pip_specs():
        pin_match = _EXACT_PIN_RE.fullmatch(spec)
        if pin_match is None:
            drifted.append(f"{package}{spec}: must be an exact '==<version>' pin")
            continue
        pinned_version = pin_match.group(1)
        versions = locked_versions.get(_normalize_package_name(package), set())
        if len(versions) != 1 or pinned_version not in versions:
            locked_desc = ", ".join(sorted(versions)) or "absent"
            drifted.append(f"{package}=={pinned_version} (uv.lock: {locked_desc})")

    assert not drifted, "relay Dockerfile dependencies drifted from uv.lock:\n" + "\n".join(drifted)
