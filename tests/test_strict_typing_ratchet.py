"""Shrink-only ratchets for strict Python (mypy) and TypeScript typing (#5500).

Enforces three invariants across ``pyproject.toml``, ``src/``, and ``gui/web/.oxlintrc.json``:

1. Global ``[tool.mypy]`` keeps all seven strict flags enabled across both
   ``src/podcast_mcp`` and ``src/podcast_relay`` without global ``ignore_missing_imports``.
   The temporary legacy-relaxation override only shrinks against ``LEGACY_MYPY_MODULES``,
   and every ``ignore_missing_imports = true`` override stays strictly third-party.
2. Per-file ``# type: ignore`` comment counts under ``src/podcast_mcp`` and
   ``src/podcast_relay`` never exceed ``TYPE_IGNORE_CAPS``, and stale entries fail.
3. Frontend ``gui/web/.oxlintrc.json`` retains ``typescript/no-explicit-any: "error"``
   and ``typescript/ban-ts-comment: "error"``.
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

STRICT_MYPY_FLAGS: tuple[str, ...] = (
    "disallow_untyped_defs",
    "disallow_incomplete_defs",
    "check_untyped_defs",
    "disallow_any_generics",
    "no_implicit_optional",
    "warn_unused_ignores",
    "strict_equality",
)
REQUIRED_MYPY_FILES: tuple[str, ...] = ("src/podcast_mcp", "src/podcast_relay")
FIRST_PARTY_PACKAGES: tuple[str, ...] = ("podcast_mcp", "podcast_relay")

_TYPE_IGNORE_RE = re.compile(r"#\s*type:\s*ignore")

LEGACY_MYPY_MODULES: frozenset[str] = frozenset(
    {
        "podcast_mcp.cli.edit",
        "podcast_mcp.cli.pipeline",
        "podcast_mcp.edits.breath_detect",
        "podcast_mcp.edits.clipped_onsets",
        "podcast_mcp.edits.cut_application",
        "podcast_mcp.edits.cut_effects",
        "podcast_mcp.edits.cut_quality",
        "podcast_mcp.edits.cut_safety",
        "podcast_mcp.edits.decisions",
        "podcast_mcp.edits.join_modes",
        "podcast_mcp.edits.loudness",
        "podcast_mcp.edits.segment_insert",
        "podcast_mcp.edits.speaker_split",
        "podcast_mcp.edits.strip_silence",
        "podcast_mcp.edits.timeline_ops",
        "podcast_mcp.edits.transcript_correct",
        "podcast_mcp.edits.unsure_words",
        "podcast_mcp.edits.verdict_cache",
        "podcast_mcp.engines.bleed_echo",
        "podcast_mcp.engines.ffmpeg",
        "podcast_mcp.engines.pcm_cache",
        "podcast_mcp.engines.prosody",
        "podcast_mcp.engines.render_invalidations",
        "podcast_mcp.engines.render_status",
        "podcast_mcp.engines.source_proxy_audio",
        "podcast_mcp.engines.timeline_render",
        "podcast_mcp.engines.transcribe",
        "podcast_mcp.engines.transcribe_pool",
        "podcast_mcp.engines.transcript_align",
        "podcast_mcp.engines.ungated_audio",
        "podcast_mcp.engines.whisper_cpp",
        "podcast_mcp.feed.render",
        "podcast_mcp.gui",
        "podcast_mcp.gui.middleware_host_binding",
        "podcast_mcp.gui.middleware_security_headers",
        "podcast_mcp.gui.middleware_share_identity",
        "podcast_mcp.gui.routes.document",
        "podcast_mcp.gui.routes.handoff",
        "podcast_mcp.gui.routes.host",
        "podcast_mcp.gui.routes.media",
        "podcast_mcp.gui.routes.project",
        "podcast_mcp.gui.routes.record_host",
        "podcast_mcp.gui.routes.record_share",
        "podcast_mcp.gui.routes.review_share",
        "podcast_mcp.gui.routes.session",
        "podcast_mcp.gui.schemas",
        "podcast_mcp.ingest.consolidate",
        "podcast_mcp.mcp.project_default",
        "podcast_mcp.mcp.tools.align",
        "podcast_mcp.mcp.tools.episode",
        "podcast_mcp.mcp.tools.timeline",
        "podcast_mcp.models.episode",
        "podcast_mcp.pipeline.runner",
        "podcast_mcp.project.history.diff",
        "podcast_mcp.project.history.manager",
        "podcast_mcp.project.history.session",
        "podcast_mcp.project.merge",
        "podcast_mcp.services.app.workspace",
        "podcast_mcp.services.collaboration.guest_requests",
        "podcast_mcp.services.collaboration.review_peaks",
        "podcast_mcp.services.document.analysis",
        "podcast_mcp.services.document.analysis_reports",
        "podcast_mcp.services.document.clip",
        "podcast_mcp.services.document.comment",
        "podcast_mcp.services.document.edit",
        "podcast_mcp.services.document.edit_suggest",
        "podcast_mcp.services.document.effects",
        "podcast_mcp.services.document.episode",
        "podcast_mcp.services.document.export_files",
        "podcast_mcp.services.document.play",
        "podcast_mcp.services.document.play_follow",
        "podcast_mcp.services.document.play_support",
        "podcast_mcp.services.document.timeline",
        "podcast_mcp.services.document.transcript",
        "podcast_mcp.services.document_sync.policy",
        "podcast_mcp.services.media.bounce",
        "podcast_mcp.services.media.ingest",
        "podcast_mcp.services.media.speaker",
        "podcast_mcp.services.media.transcript_precorrect",
        "podcast_mcp.services.pipeline.preview",
        "podcast_mcp.services.pipeline.service",
        "podcast_mcp.services.record.service",
        "podcast_mcp.services.share_auth.oauth_flow",
        "podcast_mcp.services.support.doctor",
        "podcast_mcp.util.dsp",
        "podcast_mcp.util.progress.sinks",
        "podcast_mcp.util.sqlite_open",
        "podcast_mcp.util.stream_routing",
    }
)

TYPE_IGNORE_CAPS: dict[str, int] = {
    "src/podcast_mcp/cli/ingest.py": 1,
    "src/podcast_mcp/cli/progress.py": 1,
    "src/podcast_mcp/edits/trim_suggestion.py": 1,
    "src/podcast_mcp/engines/prosody.py": 2,
    "src/podcast_mcp/extensions/collaboration.py": 2,
    "src/podcast_mcp/gui/routes/handoff.py": 1,
    "src/podcast_mcp/gui/routes/record_share.py": 1,
    "src/podcast_mcp/gui/routes/review_editor.py": 5,
    "src/podcast_mcp/gui/routes/session.py": 5,
    "src/podcast_mcp/ingest/import_folder.py": 1,
    "src/podcast_mcp/mcp/args.py": 2,
    "src/podcast_mcp/mcp/project_default.py": 2,
    "src/podcast_mcp/project/store.py": 1,
    "src/podcast_mcp/services/document/play_compose.py": 1,
    "src/podcast_mcp/services/document/play_session.py": 1,
    "src/podcast_mcp/services/media/ingest.py": 1,
    "src/podcast_mcp/services/record/commands.py": 1,
    "src/podcast_mcp/services/session_sync/service.py": 2,
    "src/podcast_mcp/util/asset_sources.py": 1,
    "src/podcast_mcp/util/hardware.py": 1,
    "src/podcast_mcp/util/process.py": 4,
    "src/podcast_mcp/util/progress/sinks.py": 1,
    "src/podcast_mcp/util/stream_routing.py": 2,
}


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


def test_global_mypy_config_enforces_strict_mode() -> None:
    data = tomllib.loads(PYPROJECT_PATH.read_text(encoding="utf-8"))
    mypy_cfg = data["tool"]["mypy"]
    assert _check_global_mypy_config(mypy_cfg) == []
    overrides = mypy_cfg.get("overrides", [])
    assert _check_mypy_overrides(overrides, pinned_legacy=LEGACY_MYPY_MODULES) == []


def test_src_type_ignores_stay_within_shrink_only_caps() -> None:
    counts = _scan_type_ignores()
    over = _over_cap(counts, TYPE_IGNORE_CAPS)
    assert not over, f"new or increased # type: ignore comments in src/: {over}"
    stale = _stale_caps(counts, TYPE_IGNORE_CAPS)
    assert not stale, f"remove stale entries from TYPE_IGNORE_CAPS: {stale}"


def test_frontend_oxlint_forbids_explicit_any_and_ts_comments() -> None:
    oxlint_cfg = json.loads(OXLINTRC_PATH.read_text(encoding="utf-8"))
    assert _check_oxlint_strict_rules(oxlint_cfg) == []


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

    counts = _scan_type_ignores(tmp_path)
    assert counts == {"src/podcast_mcp/flagged.py": 1}
    assert _over_cap(counts, {"src/podcast_mcp/flagged.py": 1}) == {}
    assert _over_cap(counts, {"src/podcast_mcp/flagged.py": 0}) == {"src/podcast_mcp/flagged.py": 1}
    assert _over_cap(counts, {}) == {"src/podcast_mcp/flagged.py": 1}
    assert _stale_caps(counts, {"src/podcast_mcp/flagged.py": 1, "src/podcast_mcp/gone.py": 1}) == [
        "src/podcast_mcp/gone.py"
    ]


def test_oxlint_guardrail_rejects_relaxed_rules() -> None:
    assert _check_oxlint_strict_rules({"rules": {"typescript/no-explicit-any": "warn"}}) != []
    assert _check_oxlint_strict_rules({"rules": {}}) != []
