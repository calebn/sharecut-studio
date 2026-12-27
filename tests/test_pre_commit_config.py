"""Self-enforcing coverage checks for ``.pre-commit-config.yaml`` hook file regexes."""

from __future__ import annotations

import re
import subprocess
from pathlib import Path

import yaml

ROOT = Path(__file__).resolve().parents[1]
PRE_COMMIT_CONFIG = ROOT / ".pre-commit-config.yaml"


def _load_hooks() -> dict[str, dict[str, object]]:
    config = yaml.safe_load(PRE_COMMIT_CONFIG.read_text(encoding="utf-8"))
    hooks: dict[str, dict[str, object]] = {}
    for repo in config["repos"]:
        for hook in repo["hooks"]:
            hooks[hook["id"]] = hook
    return hooks


def _tracked_files() -> list[str]:
    result = subprocess.run(
        ["git", "ls-files"],
        cwd=ROOT,
        check=True,
        capture_output=True,
        text=True,
    )
    return [line for line in result.stdout.splitlines() if line]


def _matching_close_paren(text: str) -> int | None:
    """Return index of the ``)`` that closes ``text[0] == '('``, handling escapes and ``[...]``."""
    depth = 0
    escaped = False
    in_class = False
    class_start = -1
    for i, ch in enumerate(text):
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if in_class:
            if ch == "]" and i > class_start + 1:
                in_class = False
            continue
        if ch == "[":
            in_class = True
            class_start = i + 1 if i + 1 < len(text) and text[i + 1] == "^" else i
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
            if depth == 0:
                return i
    return None


def _top_level_branches(pattern: str) -> list[str]:
    """Split a hook pattern into top-level ``|`` branches with accurate anchors."""
    has_caret = pattern.startswith("^")
    has_dollar = pattern.endswith("$")
    inner = pattern.removeprefix("^")
    if has_dollar:
        inner = inner[:-1]

    wraps_whole = False
    if inner.startswith("(") and _matching_close_paren(inner) == len(inner) - 1:
        if inner.startswith("(?:"):
            wraps_whole = True
            inner = inner[3:-1]
        elif not inner.startswith("(?"):
            wraps_whole = True
            inner = inner[1:-1]

    branches: list[str] = []
    start = 0
    depth = 0
    escaped = False
    in_class = False
    class_start = -1
    for i, ch in enumerate(inner):
        if escaped:
            escaped = False
            continue
        if ch == "\\":
            escaped = True
            continue
        if in_class:
            if ch == "]" and i > class_start + 1:
                in_class = False
            continue
        if ch == "[":
            in_class = True
            class_start = i + 1 if i + 1 < len(inner) and inner[i + 1] == "^" else i
            continue
        if ch == "(":
            depth += 1
        elif ch == ")":
            depth -= 1
        elif ch == "|" and depth == 0:
            branches.append(inner[start:i])
            start = i + 1
    branches.append(inner[start:])

    if wraps_whole or len(branches) == 1:
        prefix = "^" if has_caret else ""
        suffix = "$" if has_dollar else ""
        return [f"{prefix}{branch}{suffix}" for branch in branches]
    return [
        f"{'^' if has_caret and i == 0 else ''}{branch}{'$' if has_dollar and i == len(branches) - 1 else ''}"
        for i, branch in enumerate(branches)
    ]


def test_pre_commit_regexes_compile_and_have_no_dead_branches() -> None:
    assert _top_level_branches(r"^(?:a|b)$") == ["^a$", "^b$"]
    assert _top_level_branches(r"^a|b$") == ["^a", "b$"]
    assert _top_level_branches(r"^([a|b]|c\))$") == ["^[a|b]$", r"^c\)$"]

    hooks = _load_hooks()
    tracked = _tracked_files()
    assert len(hooks) >= 10

    for hook_id, hook in hooks.items():
        pattern = hook.get("files")
        if pattern is None:
            continue
        assert isinstance(pattern, str)
        compiled = re.compile(pattern)
        assert any(compiled.search(path) for path in tracked), (
            f"Hook {hook_id!r} files regex matched zero tracked files"
        )
        for branch_pattern in _top_level_branches(pattern):
            branch_re = re.compile(branch_pattern)
            assert any(branch_re.search(path) for path in tracked), (
                f"Hook {hook_id!r} branch {branch_pattern!r} matched zero tracked files"
            )


def test_keymap_cheatsheet_covers_split_catalogs_and_gestures() -> None:
    hooks = _load_hooks()
    regex = re.compile(str(hooks["keymap-cheatsheet"]["files"]))

    commands_dir = ROOT / "gui/web/src/commands"
    catalogs = sorted(
        p.relative_to(ROOT).as_posix()
        for p in commands_dir.glob("*.ts")
        if "catalog" in p.name.lower() and not p.name.endswith(".test.ts")
    )
    assert len(catalogs) >= 10
    for path in [*catalogs, "gui/web/src/commands/gestures.ts"]:
        assert regex.search(path), f"keymap-cheatsheet missed {path}"

    keymap_files = sorted(
        p.relative_to(ROOT).as_posix()
        for p in (ROOT / "gui/web/src/keymap").glob("*.ts")
        if not p.name.endswith(".test.ts")
    )
    assert len(keymap_files) >= 3
    for path in keymap_files:
        assert regex.search(path), f"keymap-cheatsheet missed keymap module {path}"

    assert not regex.search("gui/web/src/commands/gestures.test.ts")
    assert not regex.search("gui/web/src/commands/catalog.test.ts")


def test_document_sync_hooks_cover_split_payloads_and_registries() -> None:
    hooks = _load_hooks()
    schema_re = re.compile(str(hooks["document-command-schema"]["files"]))
    caps_pattern = str(hooks["capabilities-manifest"]["files"])
    caps_re = re.compile(caps_pattern)

    # Do not keep stale single-file literals alongside gui/web/src/.
    assert r"gui/web/src/commands/catalog\.ts" not in caps_pattern
    assert r"gui/web/src/keymap/registry\.ts" not in caps_pattern

    doc_sync_dir = ROOT / "src/podcast_mcp/services/document_sync"
    payloads = sorted(p.relative_to(ROOT).as_posix() for p in doc_sync_dir.glob("*payloads*.py"))
    registries = sorted(p.relative_to(ROOT).as_posix() for p in doc_sync_dir.glob("registry*.py"))
    assert len(payloads) >= 12
    assert len(registries) >= 11

    for path in payloads:
        assert schema_re.search(path), f"document-command-schema missed {path}"
        assert caps_re.search(path), f"capabilities-manifest missed {path}"
    for path in registries:
        assert caps_re.search(path), f"capabilities-manifest missed {path}"


def test_decisions_index_and_docs_site_cover_e2e_compat_and_guest_routes() -> None:
    from script_loader import load_script

    decisions_index = load_script("decisions_index", register=True)
    hooks = _load_hooks()
    decisions_re = re.compile(str(hooks["decisions-index"]["files"]))
    docs_site_re = re.compile(str(hooks["docs-site-contract"]["files"]))
    caps_re = re.compile(str(hooks["capabilities-manifest"]["files"]))

    for suite in ("gui/web/e2e-compat", "gui/web/e2e-storybook"):
        specs = sorted(p.relative_to(ROOT).as_posix() for p in (ROOT / suite).glob("*.spec.ts"))
        assert specs
        for path in specs:
            assert decisions_re.search(path), f"decisions-index missed {path}"

    decisions, problems = decisions_index.collect(ROOT)
    assert not problems
    test_ref_re = decisions_index._TEST_REF_RE
    enforced_files = {
        m.group("path")
        for d in decisions
        for ref in d.enforced_by
        if (m := test_ref_re.match(ref)) is not None
    }
    assert any(p.startswith("gui/web/e2e-storybook/") for p in enforced_files)
    for path in sorted(enforced_files):
        assert decisions_re.search(path), f"decisions-index missed enforced-by target {path}"

    for path in (
        "src/podcast_mcp/services/remote_mcp/allowlist.py",
        "src/podcast_mcp/services/remote_mcp/tools.py",
        "src/podcast_mcp/gui/routes/review_share.py",
        "src/podcast_mcp/gui/routes/review_editor.py",
        "src/podcast_mcp/gui/routes/record_share.py",
        "src/podcast_mcp/gui/routes/remote_mcp.py",
        "src/podcast_mcp/gui/routes/live_approvals.py",
        "src/podcast_mcp/gui/response_schemas_review.py",
        "src/podcast_mcp/gui/response_schemas_record.py",
    ):
        assert docs_site_re.search(path), f"docs-site-contract missed {path}"

    for path in (
        "scripts/mcp_tool_discovery.py",
        "src/podcast_mcp/util/mcp_profiles.py",
        "docs/mcp-setup.md",
    ):
        assert caps_re.search(path), f"capabilities-manifest missed {path}"
