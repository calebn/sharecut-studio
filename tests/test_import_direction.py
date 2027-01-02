"""Services must not import podcast_mcp.gui at module level for projection types."""

from __future__ import annotations

import ast
import json
import subprocess
import sys
from collections.abc import Sequence
from pathlib import Path

_REPO = Path(__file__).resolve().parents[1]
_SRC = _REPO / "src" / "podcast_mcp"

_NO_TOP_LEVEL_GUI = (
    "services/document_sync/projections.py",
    "services/document_sync/service.py",
    "services/collaboration/share.py",
    "services/collaboration/share_access.py",
    "services/collaboration/share_comments.py",
    "services/collaboration/share_playback.py",
    "services/collaboration/share_present.py",
    "services/collaboration/share_preview.py",
    "services/collaboration/share_record_mint.py",
    "services/collaboration/share_revoke.py",
    "services/collaboration/share_room_revoke.py",
    "services/collaboration/share_sanitize.py",
    "services/collaboration/share_service_base.py",
    "services/collaboration/share_views.py",
)


def _gui_modules(node: ast.AST) -> list[str]:
    found: list[str] = []
    if isinstance(node, ast.Import):
        for alias in node.names:
            if alias.name == "podcast_mcp.gui" or alias.name.startswith("podcast_mcp.gui."):
                found.append(alias.name)
    elif isinstance(node, ast.ImportFrom):
        mod = node.module or ""
        if mod == "podcast_mcp.gui" or mod.startswith("podcast_mcp.gui."):
            found.append(mod)
    return found


def _top_level_gui_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in tree.body:
        found.extend(_gui_modules(node))
    return found


def _all_gui_imports(path: Path) -> list[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
    found: list[str] = []
    for node in ast.walk(tree):
        found.extend(_gui_modules(node))
    return found


def test_projection_services_have_no_top_level_gui_imports() -> None:
    offenders: list[str] = []
    for rel in _NO_TOP_LEVEL_GUI:
        path = _SRC / rel
        for name in _top_level_gui_imports(path):
            offenders.append(f"{rel}: {name}")
    assert not offenders, "services must not import podcast_mcp.gui at module level:\n" + "\n".join(
        offenders
    )


def test_projection_types_have_no_gui_imports() -> None:
    rel = "services/document_sync/projection_types.py"
    found = _all_gui_imports(_SRC / rel)
    assert not found, f"{rel} must stay GUI-free, found: {found}"


def test_share_playback_has_no_gui_imports() -> None:
    rel = "services/collaboration/share_playback.py"
    found = _all_gui_imports(_SRC / rel)
    assert not found, f"{rel} must stay GUI-free, found: {found}"


def test_gui_launch_has_no_gui_imports() -> None:
    rel = "services/app/gui_launch.py"
    found = _all_gui_imports(_SRC / rel)
    assert not found, f"{rel} must stay GUI-free, found: {found}"


def test_document_sync_projection_modules_have_no_gui_imports() -> None:
    for rel in (
        "services/document_sync/service.py",
        "services/document_sync/projection_assembler.py",
        "services/document_sync/projection_mapper.py",
        "services/document_sync/projection_types.py",
    ):
        found = _all_gui_imports(_SRC / rel)
        assert not found, f"{rel} must stay GUI-free, found: {found}"


def _cut_stack_modules() -> tuple[str, ...]:
    edits_dir = _SRC / "edits"
    cut_modules = sorted(f"podcast_mcp.edits.{path.stem}" for path in edits_dir.glob("cut_*.py"))
    assert cut_modules, "expected split cut_* modules under src/podcast_mcp/edits/"
    assert "podcast_mcp.edits.cut_source_remove" in cut_modules
    assert "podcast_mcp.edits.cut_application" in cut_modules
    return (*cut_modules, "podcast_mcp.edits.tighten", "podcast_mcp.edits.transcript_cuts")


def _loaded_cut_stack(entry_modules: Sequence[str], cut_stack: Sequence[str]) -> list[str]:
    script = (
        "import importlib, json, sys;"
        "entries, stack = json.loads(sys.argv[1]), json.loads(sys.argv[2]);"
        "[importlib.import_module(m) for m in entries];"
        "loaded = [m for m in stack if m in sys.modules"
        " or any(k.startswith(f'{m}.') for k in sys.modules)];"
        "print(json.dumps(loaded))"
    )
    done = subprocess.run(
        [
            sys.executable,
            "-c",
            script,
            json.dumps(list(entry_modules)),
            json.dumps(list(cut_stack)),
        ],
        capture_output=True,
        text=True,
        check=True,
    )
    return list(json.loads(done.stdout))


def test_importing_one_edits_module_loads_no_cut_stack() -> None:
    """``podcast_mcp.edits`` resolves its names lazily, so a leaf import does not drag in
    any split ``cut_*`` module, ``tighten``, or ``transcript_cuts`` (the cycle the cut
    modules once hid behind inline imports, #1813)."""
    cut_stack = _cut_stack_modules()
    assert _loaded_cut_stack(["podcast_mcp.edits.ripple"], cut_stack) == []

    # Negative check: importing any cut-stack entry point IS caught across split cut_* modules.
    loaded_from_remove = _loaded_cut_stack(["podcast_mcp.edits.cut_source_remove"], cut_stack)
    assert "podcast_mcp.edits.cut_source_remove" in loaded_from_remove
    loaded_from_apply = _loaded_cut_stack(["podcast_mcp.edits.cut_application"], cut_stack)
    assert {
        "podcast_mcp.edits.cut_application",
        "podcast_mcp.edits.cut_source_remove",
    } <= set(loaded_from_apply)


def test_engines_import_nothing_from_edits() -> None:
    """``engines`` sits below ``edits``: no engines module imports it, inline or not (#1813)."""
    offenders: list[str] = []
    for path in sorted((_SRC / "engines").rglob("*.py")):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"), filename=str(path))):
            if isinstance(node, ast.Import):
                names = [a.name for a in node.names]
            elif isinstance(node, ast.ImportFrom):
                mod = node.module or ""
                names = [mod] + (
                    [f"{mod}.{a.name}" for a in node.names] if mod == "podcast_mcp" else []
                )
            else:
                continue
            if any(n == "podcast_mcp.edits" or n.startswith("podcast_mcp.edits.") for n in names):
                offenders.append(f"{path.relative_to(_SRC)}:{node.lineno}")
    assert not offenders, offenders
