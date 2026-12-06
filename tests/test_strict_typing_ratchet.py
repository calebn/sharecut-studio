"""Strict typing guardrails for Python (mypy) and TypeScript (#5500).

Enforces four invariants across ``pyproject.toml``, ``src/``, ``scripts/``, and ``gui/web/``:

1. Global ``[tool.mypy]`` keeps all seven strict flags enabled across ``src/podcast_mcp``,
   ``src/podcast_relay``, and ``scripts`` without global ``ignore_missing_imports``.
   Zero legacy first-party module overrides are allowed (``LEGACY_MYPY_MODULES`` is empty),
   and every ``ignore_missing_imports = true`` override stays strictly third-party.
2. Zero ``# type: ignore`` comments exist under ``src/podcast_mcp``, ``src/podcast_relay``,
   or ``scripts`` (``TYPE_IGNORE_CAPS`` is empty).
3. Frontend ``gui/web/.oxlintrc.json`` retains ``typescript/no-explicit-any: "error"``
   and ``typescript/ban-ts-comment: "error"``.
4. Frontend ``gui/web/tsconfig.app.json`` (extended by ``tsconfig.stories.json``) and
   ``gui/web/tsconfig.node.json`` keep ``strict`` and ``noUncheckedIndexedAccess`` enabled.
"""

from __future__ import annotations

import io
import json
import re
import tokenize
import tomllib
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
PYPROJECT_PATH = ROOT / "pyproject.toml"
SRC_ROOT = ROOT / "src"
OXLINTRC_PATH = ROOT / "gui" / "web" / ".oxlintrc.json"
TSCONFIG_PATHS: tuple[Path, ...] = (
    ROOT / "gui" / "web" / "tsconfig.app.json",
    ROOT / "gui" / "web" / "tsconfig.node.json",
)

STRICT_MYPY_FLAGS: tuple[str, ...] = (
    "disallow_untyped_defs",
    "disallow_incomplete_defs",
    "check_untyped_defs",
    "disallow_any_generics",
    "no_implicit_optional",
    "warn_unused_ignores",
    "strict_equality",
)
REQUIRED_MYPY_FILES: tuple[str, ...] = ("src/podcast_mcp", "src/podcast_relay", "scripts")
FIRST_PARTY_PACKAGES: tuple[str, ...] = ("podcast_mcp", "podcast_relay", "scripts")

_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore")

LEGACY_MYPY_MODULES: frozenset[str] = frozenset()

TYPE_IGNORE_CAPS: dict[str, int] = {}


def _is_first_party_module(name: str) -> bool:
    return any(name == pkg or name.startswith(f"{pkg}.") for pkg in FIRST_PARTY_PACKAGES)


def _module_exists_on_disk(module_name: str, src_root: Path = SRC_ROOT) -> bool:
    rel = Path(*module_name.split("."))
    return (src_root / f"{rel}.py").is_file() or (src_root / rel / "__init__.py").is_file()


def _override_modules(override: dict[str, Any]) -> list[str]:
    raw = override.get("module", [])
    if isinstance(raw, str):
        return [raw]
    if isinstance(raw, list):
        return [str(item) for item in raw]
    return []


def _check_global_mypy_config(mypy_cfg: dict[str, Any]) -> list[str]:
    """Return violations in global ``[tool.mypy]`` configuration."""
    errors: list[str] = []
    files = mypy_cfg.get("files", [])
    for required in REQUIRED_MYPY_FILES:
        if required not in files:
            errors.append(f"[tool.mypy].files must include {required!r}")
    if mypy_cfg.get("explicit_package_bases") is not True:
        errors.append("[tool.mypy].explicit_package_bases must be true")
    if "src" not in mypy_cfg.get("mypy_path", []):
        errors.append("[tool.mypy].mypy_path must include 'src'")
    if mypy_cfg.get("ignore_missing_imports", False) is not False:
        errors.append("[tool.mypy] must not enable global ignore_missing_imports")
    for flag in STRICT_MYPY_FLAGS:
        if mypy_cfg.get(flag) is not True:
            errors.append(f"[tool.mypy].{flag} must be true")
    return errors


def _check_mypy_overrides(
    overrides: list[dict[str, Any]],
    *,
    pinned_legacy: frozenset[str],
    src_root: Path = SRC_ROOT,
) -> list[str]:
    """Return violations across ``[[tool.mypy.overrides]]`` blocks."""
    errors: list[str] = []
    legacy_blocks: list[dict[str, Any]] = []

    for index, override in enumerate(overrides):
        modules = _override_modules(override)
        if override.get("ignore_missing_imports") is True:
            bad = [mod for mod in modules if _is_first_party_module(mod)]
            if bad:
                errors.append(
                    f"override[{index}] sets ignore_missing_imports on first-party modules: {bad}"
                )
            continue
        legacy_blocks.append(override)

    if len(legacy_blocks) > 1:
        errors.append(f"expected at most 1 legacy override block, found {len(legacy_blocks)}")
        return errors

    if legacy_blocks and not pinned_legacy:
        errors.append("legacy mypy override block must not exist once LEGACY_MYPY_MODULES is empty")

    legacy_modules: list[str] = _override_modules(legacy_blocks[0]) if legacy_blocks else []
    if legacy_blocks:
        block = legacy_blocks[0]
        if block.get("check_untyped_defs") is False:
            errors.append("legacy override must not disable check_untyped_defs")
        if block.get("no_implicit_optional") is False:
            errors.append("legacy override must not disable no_implicit_optional")

    if legacy_modules != sorted(legacy_modules):
        errors.append("legacy mypy override module list must be sorted")
    if len(legacy_modules) != len(set(legacy_modules)):
        errors.append("legacy mypy override module list must not contain duplicates")

    relay_mods = [
        mod for mod in legacy_modules if mod == "podcast_relay" or mod.startswith("podcast_relay.")
    ]
    if relay_mods:
        errors.append(f"podcast_relay modules must not be in legacy allowlist: {relay_mods}")

    missing_files = [mod for mod in legacy_modules if not _module_exists_on_disk(mod, src_root)]
    if missing_files:
        errors.append(f"legacy override modules missing on disk: {missing_files}")

    added = sorted(set(legacy_modules) - pinned_legacy)
    if added:
        errors.append(f"new modules added to legacy mypy allowlist: {added}")

    stale = sorted(pinned_legacy - set(legacy_modules))
    if stale:
        errors.append(f"stale entries in LEGACY_MYPY_MODULES (remove them): {stale}")

    return errors


def _count_type_ignores_in_source(source: str) -> int:
    """Count ``# type: ignore`` comments using Python tokenization (ignores strings)."""
    count = 0
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if tok.type == tokenize.COMMENT and _TYPE_IGNORE_RE.search(tok.string):
            count += 1
    return count


def _scan_type_ignores(root: Path = ROOT) -> dict[str, int]:
    counts: dict[str, int] = {}
    for pkg in REQUIRED_MYPY_FILES:
        pkg_dir = root / pkg
        if not pkg_dir.exists():
            continue
        for path in sorted(pkg_dir.rglob("*.py")):
            n = _count_type_ignores_in_source(path.read_text(encoding="utf-8"))
            if n:
                counts[path.relative_to(root).as_posix()] = n
    return counts


def _over_cap(counts: dict[str, int], caps: dict[str, int]) -> dict[str, int]:
    return {path: count for path, count in counts.items() if count > caps.get(path, 0)}


def _stale_caps(counts: dict[str, int], caps: dict[str, int]) -> list[str]:
    return sorted(path for path in caps if path not in counts)


def _check_oxlint_strict_rules(oxlint_cfg: dict[str, Any]) -> list[str]:
    rules = oxlint_cfg.get("rules", {})
    errors: list[str] = []
    for rule in ("typescript/no-explicit-any", "typescript/ban-ts-comment"):
        if rules.get(rule) != "error":
            errors.append(f"gui/web/.oxlintrc.json rule {rule!r} must be 'error'")
    return errors


def _strip_jsonc_comments(text: str) -> str:
    return re.sub(r"/\*.*?\*/", "", text, flags=re.DOTALL)


def _check_tsconfig_strict_flags(tsconfig: dict[str, Any], *, name: str) -> list[str]:
    opts = tsconfig.get("compilerOptions", {})
    errors: list[str] = []
    for flag in ("strict", "noUncheckedIndexedAccess"):
        if opts.get(flag) is not True:
            errors.append(f"{name} compilerOptions.{flag} must be true")
    return errors


def test_global_mypy_config_enforces_strict_mode() -> None:
    data = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    mypy_cfg = data["tool"]["mypy"]
    assert _check_global_mypy_config(mypy_cfg) == []
    overrides = mypy_cfg.get("overrides", [])
    assert _check_mypy_overrides(overrides, pinned_legacy=LEGACY_MYPY_MODULES) == []


def test_src_and_scripts_have_zero_type_ignores() -> None:
    counts = _scan_type_ignores()
    over = _over_cap(counts, TYPE_IGNORE_CAPS)
    assert not over, f"new or increased # type: ignore comments in src/ or scripts/: {over}"
    stale = _stale_caps(counts, TYPE_IGNORE_CAPS)
    assert not stale, f"remove stale entries from TYPE_IGNORE_CAPS: {stale}"


def test_frontend_oxlint_forbids_explicit_any_and_ts_comments() -> None:
    oxlint_cfg = json.loads(OXLINTRC_PATH.read_text(encoding="utf-8"))
    assert _check_oxlint_strict_rules(oxlint_cfg) == []


def test_frontend_tsconfigs_enforce_strict_and_no_unchecked_indexed_access() -> None:
    for path in TSCONFIG_PATHS:
        cfg = json.loads(_strip_jsonc_comments(path.read_text(encoding="utf-8")))
        assert _check_tsconfig_strict_flags(cfg, name=path.name) == []


def test_ratchet_helpers_catch_mypy_config_regressions(tmp_path: Path) -> None:
    src_root = tmp_path / "src"
    (src_root / "podcast_mcp").mkdir(parents=True)
    (src_root / "podcast_mcp" / "mod_a.py").write_text("", encoding="utf-8")
    (src_root / "podcast_mcp" / "mod_b.py").write_text("", encoding="utf-8")
    (src_root / "podcast_relay").mkdir(parents=True)
    (src_root / "podcast_relay" / "relay_mod.py").write_text("", encoding="utf-8")

    bad_global = {
        "files": ["src/podcast_mcp"],
        "ignore_missing_imports": True,
        "disallow_untyped_defs": False,
    }
    global_errors = _check_global_mypy_config(bad_global)
    assert any("src/podcast_relay" in e for e in global_errors)
    assert any("scripts" in e for e in global_errors)
    assert any("explicit_package_bases" in e for e in global_errors)
    assert any("mypy_path" in e for e in global_errors)
    assert any("ignore_missing_imports" in e for e in global_errors)
    assert any("disallow_untyped_defs" in e for e in global_errors)

    bad_overrides = [
        {"module": ["podcast_mcp.mod_a"], "ignore_missing_imports": True},
        {
            "module": [
                "podcast_mcp.mod_b",
                "podcast_mcp.mod_a",
                "podcast_mcp.mod_a",
                "podcast_mcp.missing",
                "podcast_relay.relay_mod",
            ],
            "disallow_untyped_defs": False,
            "check_untyped_defs": False,
            "no_implicit_optional": False,
        },
        {"module": ["podcast_mcp.mod_b"], "disallow_untyped_defs": False},
    ]
    override_errors = _check_mypy_overrides(
        bad_overrides,
        pinned_legacy=frozenset({"podcast_mcp.mod_a", "podcast_mcp.stale"}),
        src_root=src_root,
    )
    assert any("first-party" in e for e in override_errors)
    assert any("at most 1 legacy override block" in e for e in override_errors)

    single_bad_override = [bad_overrides[1]]
    single_errors = _check_mypy_overrides(
        single_bad_override,
        pinned_legacy=frozenset({"podcast_mcp.mod_a", "podcast_mcp.stale"}),
        src_root=src_root,
    )
    assert any("check_untyped_defs" in e for e in single_errors)
    assert any("no_implicit_optional" in e for e in single_errors)
    assert any("sorted" in e for e in single_errors)
    assert any("duplicates" in e for e in single_errors)
    assert any("podcast_relay" in e for e in single_errors)
    assert any("missing on disk" in e for e in single_errors)
    assert any("new modules added" in e for e in single_errors)
    assert any("stale entries" in e for e in single_errors)

    empty_pin_errors = _check_mypy_overrides(
        [{"module": ["podcast_mcp.mod_a"], "disallow_untyped_defs": False}],
        pinned_legacy=frozenset(),
        src_root=src_root,
    )
    assert any("must not exist once LEGACY_MYPY_MODULES is empty" in e for e in empty_pin_errors)


def test_ratchet_helpers_ignore_strings_and_catch_new_or_stale_type_ignores(
    tmp_path: Path,
) -> None:
    pkg = tmp_path / "src" / "podcast_mcp"
    pkg.mkdir(parents=True)
    (pkg / "clean.py").write_text(
        'DOC = "# type: ignore[fake]"\nPATTERN = r"#\\s*type:\\s*ignore"\nx = 1\n',
        encoding="utf-8",
    )
    (pkg / "flagged.py").write_text(
        "x = 1  # type: ignore[assignment]\n",
        encoding="utf-8",
    )

    scripts_dir = tmp_path / "scripts"
    scripts_dir.mkdir(parents=True)
    (scripts_dir / "bad_script.py").write_text(
        "y = 2  # type: ignore[assignment]\n",
        encoding="utf-8",
    )

    counts = _scan_type_ignores(tmp_path)
    assert counts == {"src/podcast_mcp/flagged.py": 1, "scripts/bad_script.py": 1}
    assert _over_cap(counts, {"src/podcast_mcp/flagged.py": 1}) == {"scripts/bad_script.py": 1}
    assert _over_cap(counts, {"src/podcast_mcp/flagged.py": 0, "scripts/bad_script.py": 1}) == {
        "src/podcast_mcp/flagged.py": 1
    }
    assert _over_cap(counts, {}) == {"src/podcast_mcp/flagged.py": 1, "scripts/bad_script.py": 1}
    assert _stale_caps(counts, {"src/podcast_mcp/flagged.py": 1, "src/podcast_mcp/gone.py": 1}) == [
        "src/podcast_mcp/gone.py"
    ]


def test_oxlint_guardrail_rejects_relaxed_rules() -> None:
    assert _check_oxlint_strict_rules({"rules": {"typescript/no-explicit-any": "warn"}}) != []
    assert _check_oxlint_strict_rules({"rules": {}}) != []


def test_tsconfig_guardrail_rejects_relaxed_flags() -> None:
    assert _check_tsconfig_strict_flags({"compilerOptions": {"strict": True}}, name="app") != []
    assert (
        _check_tsconfig_strict_flags(
            {"compilerOptions": {"noUncheckedIndexedAccess": True}}, name="app"
        )
        != []
    )
