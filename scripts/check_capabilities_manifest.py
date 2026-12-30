#!/usr/bin/env python3
"""Validate contracts/capabilities.manifest.json against live COMMANDS/keymap/MCP/skills."""

from __future__ import annotations

import json
import re
import shlex
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
MANIFEST = ROOT / "contracts" / "capabilities.manifest.json"
SCHEMA = ROOT / "schemas" / "capabilities.manifest.schema.json"
EDIT_SURFACE = ROOT / "contracts" / "edit-surface.json"
EDIT_SURFACE_SCHEMA = ROOT / "schemas" / "edit-surface.schema.json"
DOCUMENT_COMMAND_SCHEMA = ROOT / "schemas" / "document-commands.schema.json"
GUI_SRC = ROOT / "gui" / "web" / "src"
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


CATALOG_SOURCES = (
    "catalog.ts",
    "catalogDeliver.ts",
    "catalogEditClips.ts",
    "catalogHistory.ts",
    "catalogRangeTrack.ts",
    "catalogRecordSession.ts",
    "catalogStorage.ts",
    "catalogTimelineKeys.ts",
    "catalogTimelineView.ts",
    "catalogTransportNav.ts",
    "catalogVideo.ts",
    "roomToneCatalog.ts",
)
KEYMAP_SOURCES = (
    ("registry.ts", "const KEY_BINDINGS", "] as const"),
    ("registryHistory.ts", "export const HISTORY_KEY_BINDINGS", "\n];"),
    ("registryVideo.ts", "export const VIDEO_KEY_BINDINGS", "\n];"),
    ("registryView.ts", "export const VIEW_KEY_BINDINGS", "\n];"),
)


def _command_ids() -> set[str]:
    text = "".join(
        (GUI_SRC / "commands" / name).read_text(encoding="utf-8") for name in CATALOG_SOURCES
    )
    return set(re.findall(r'^\s+id:\s*"([^"]+)"', text, re.M))


def _keymap_block() -> str:
    blocks: list[str] = []
    for name, opener, closer in KEYMAP_SOURCES:
        text = (GUI_SRC / "keymap" / name).read_text(encoding="utf-8")
        start = text.index(opener)
        blocks.append(text[start : text.index(closer, start)])
    return "\n".join(blocks)


def _unescape_ts_string(captured: str) -> str:
    """Undo common TS/JSON-style escapes from regex captures of source text."""
    out: list[str] = []
    i = 0
    while i < len(captured):
        if captured[i] == "\\" and i + 1 < len(captured):
            out.append(captured[i + 1])
            i += 2
            continue
        out.append(captured[i])
        i += 1
    return "".join(out)


def _keyless_keymap_ids() -> set[str]:
    out: set[str] = set()
    for chunk in re.split(r"\n  \{\n", _keymap_block())[1:]:
        id_m = re.search(r'id:\s*"([^"]+)"', chunk)
        if id_m and re.search(r"keys:\s*\[\s*\]", chunk):
            out.add(id_m.group(1))
    return out


def _keymap_chords() -> dict[str, str]:
    block = _keymap_block()
    out: dict[str, str] = {}
    for chunk in re.split(r"\n  \{\n", block)[1:]:
        id_m = re.search(r'id:\s*"([^"]+)"', chunk)
        if not id_m:
            continue
        cid = id_m.group(1)
        # The manifest names a command's main chord; a laptop alias is a second one.
        if re.search(r"keys:\s*\[\s*\]", chunk) or "laptopAlias: true" in chunk:
            continue
        notes_m = re.search(r'notes:\s*"([^"]*)"', chunk)
        display_m = re.search(r'displayKeys:\s*"([^"]+)"', chunk)
        req_mod = "requireMod: true" in chunk
        req_alt = "requireAlt: true" in chunk
        req_shift = "requireShift: true" in chunk
        keys_m = re.search(r'keys:\s*\[((?:\s*"(?:[^"\\]|\\.)*"\s*,?)+)\s*\]', chunk)
        key_vals = [
            _unescape_ts_string(v)
            for v in re.findall(r'"([^"]+)"', keys_m.group(1) if keys_m else "")
        ]
        primary = key_vals[0] if key_vals else ""
        if display_m:
            shown = _unescape_ts_string(display_m.group(1))
            out[cid] = f"Alt+{shown}" if req_alt else shown
            continue
        if notes_m:
            head = re.split(r"(?:\s+[—\-]|:)", _unescape_ts_string(notes_m.group(1)), maxsplit=1)[
                0
            ].strip()
            if (
                head.startswith("Mod")
                or head
                in {
                    "Space",
                    "Escape",
                    "Shift+F10",
                    "Shift+T",
                    "Backspace",
                    "Delete",
                    "ArrowLeft",
                    "ArrowRight",
                    "=",
                    "-",
                    "\\",
                    "?",
                    "K",
                    "M",
                    "S",
                    "V",
                    "C",
                    "1",
                    "2",
                    "3",
                    "4",
                }
                or (len(head) <= 2 and head.isalnum())
            ):
                out[cid] = head
                continue
        if primary in (" ", "Space"):
            chord = "Shift+Space" if req_shift else "Space"
        elif req_alt:
            chord = f"Alt+{primary}"
        elif req_mod and req_shift:
            chord = f"Mod+Shift+{primary}"
        elif req_mod:
            chord = f"Mod+{primary}"
        elif req_shift:
            chord = f"Shift+{primary}"
        else:
            chord = primary
        out[cid] = chord
    return out


def _touch_gestures() -> list[str]:
    """TOUCH_GESTURES keys from the touch input contract, in order."""
    text = (ROOT / "gui/web/src/timeline/inputContract.ts").read_text(encoding="utf-8")
    start = text.index("export const TOUCH_GESTURES")
    block = text[start : text.index("} as const", start)]
    return re.findall(r'^\s+"?([a-z][a-z-]*)"?:', block, re.M)


def touch_errors(caps: list[dict[str, Any]], schema: dict[str, Any] | None) -> list[str]:
    """The touch column names only the grammar's gestures, on command rows.

    Which commands each gesture runs is derived from the grammar itself and
    checked by gui/web/src/timeline/inputContract.manifest.test.ts.
    """
    errors: list[str] = []
    vocabulary = _touch_gestures()
    if schema is not None:
        enum = schema["$defs"]["capability"]["properties"]["surfaces"]["properties"]["touch"][
            "items"
        ]["enum"]
        if enum != vocabulary:
            errors.append(
                "schema surfaces.touch enum must equal inputContract.ts TOUCH_GESTURES "
                f"(schema={enum}, contract={vocabulary})"
            )
    for cap in caps:
        surfaces = cap.get("surfaces") or {}
        touch = surfaces.get("touch")
        if touch is None:
            continue
        cid = cap.get("id", "<unknown>")
        if not surfaces.get("command"):
            errors.append(f"{cid}: surfaces.touch requires surfaces.command")
        for gesture in _as_list(touch):
            if gesture not in vocabulary:
                errors.append(f"{cid}: unknown touch gesture {gesture!r}")
    return errors


def _mcp_tools() -> set[str]:
    from scripts.mcp_tool_discovery import discover_mcp_tool_names

    return discover_mcp_tool_names()


def _cli_root() -> Any:
    """The real ``podcast`` click tree (Typer app plus installed CLI extensions)."""
    import typer

    from podcast_mcp.cli.main import app

    return typer.main.get_command(app)


def _cli_entry_error(entry: str, root: Any) -> str | None:
    """Why ``entry`` (``podcast <group> <cmd> [--opt …]``) names no real command, or None."""
    tokens = shlex.split(entry)
    if not tokens or tokens[0] != "podcast":
        return "must start with `podcast`"
    cmd = root
    path = ["podcast"]
    rest = tokens[1:]
    while rest and not rest[0].startswith("-"):
        sub = getattr(cmd, "commands", {}).get(rest[0])
        if sub is None:
            return f"has no command `{' '.join([*path, rest[0]])}`"
        cmd, path, rest = sub, [*path, rest[0]], rest[1:]
    options = {o for param in cmd.params for o in (*param.opts, *param.secondary_opts)}
    for tok in rest:
        if tok.startswith("-") and tok.split("=", 1)[0] not in options:
            return f"`{' '.join(path)}` has no option {tok.split('=', 1)[0]}"
    return None


def cli_surface_errors(cap: dict[str, Any], root: Any) -> list[str]:
    """Each ``surfaces.cli`` entry must resolve in the Typer tree, like MCP names."""
    cid = cap.get("id", "<unknown>")
    errors: list[str] = []
    for entry in _as_list((cap.get("surfaces") or {}).get("cli")):
        problem = _cli_entry_error(entry, root)
        if problem:
            errors.append(f"{cid}: cli {entry!r} {problem}")
    return errors


def _skill_description_nonempty(frontmatter: str) -> bool:
    """True if ``description:`` has a non-empty value (inline or folded block)."""
    m = re.search(r"^description:\s*(.*)$", frontmatter, re.M)
    if not m:
        return False
    rest = m.group(1).strip()
    if rest and rest not in {">", ">-", "|", "|-", "|+", ">+"}:
        return bool(rest.strip("\"'"))
    # Folded/literal: any indented non-empty line until next top-level key
    after = frontmatter[m.end() :]
    for line in after.splitlines():
        if re.match(r"^[a-zA-Z_][\w-]*:", line):
            break
        if line.strip():
            return True
    return False


def _skills() -> set[str]:
    """Return skill names; validates YAML frontmatter (name + description)."""
    names: set[str] = set()
    errors: list[str] = []
    for path in sorted((ROOT / ".agents" / "skills").glob("*/SKILL.md")):
        rel = path.relative_to(ROOT)
        text = path.read_text(encoding="utf-8")
        dir_name = path.parent.name
        if not text.startswith("---"):
            errors.append(f"{rel}: missing YAML frontmatter")
            continue
        end = text.find("\n---", 3)
        if end < 0:
            errors.append(f"{rel}: unclosed YAML frontmatter")
            continue
        fm = text[3:end]
        name_m = re.search(r"^name:\s*(.+)$", fm, re.M)
        if not name_m:
            errors.append(f"{rel}: missing name: in frontmatter")
            continue
        name = name_m.group(1).strip().strip("\"'")
        if name != dir_name:
            errors.append(f"{rel}: name {name!r} != directory {dir_name!r}")
        if not _skill_description_nonempty(fm):
            errors.append(f"{rel}: missing or empty description: in frontmatter")
        names.add(name)
    if errors:
        raise ValueError("skill frontmatter:\n  - " + "\n  - ".join(errors))
    return names


def _as_list(value: object) -> list[str]:
    if value is None:
        return []
    if isinstance(value, str):
        return [value]
    if isinstance(value, list):
        return [str(x) for x in value]
    raise TypeError(f"expected str|list, got {type(value)}")


def presence_errors(cap: dict[str, Any]) -> list[str]:
    """GUI surfaces must declare Look/Hear/Do via a presence block."""
    cid = cap.get("id", "<unknown>")
    surfaces = cap.get("surfaces") or {}
    if not surfaces.get("gui"):
        return []
    presence = cap.get("presence")
    errors: list[str] = []
    if not isinstance(presence, dict):
        errors.append(
            f"{cid}: surfaces.gui requires a presence block (cursor/follow classification)"
        )
        return errors
    if presence.get("cursor") == "anchor" and not presence.get("anchor"):
        errors.append(f"{cid}: presence.cursor=anchor requires presence.anchor pattern")
    if (
        presence.get("follow") in {"look", "hear"}
        and (cap.get("omit") or {}).get("guest")
        and not presence.get("guest_fallback")
    ):
        errors.append(f"{cid}: host-only followable capability needs presence.guest_fallback")
    return errors


def mcp_surface_errors(cap: dict[str, Any]) -> list[str]:
    """Host MCP names only, each listed once per row.

    One tool may serve several capabilities (cut_time_range_tool serves several cut
    rows), so a name may repeat across rows.
    """
    cid = cap.get("id", "<unknown>")
    names = _as_list((cap.get("surfaces") or {}).get("mcp"))
    errors = [
        f"duplicate mcp {n} ({cid})" for n in sorted({n for n in names if names.count(n) > 1})
    ]
    errors.extend(
        f"{cid}: do not put guest_* MCP names in the host manifest "
        f"({n}); share ACL is share_capabilities.py + allowlist.py"
        for n in names
        if n.startswith("guest_")
    )
    return errors


EFFECTS = frozenset({"project", "session", "view"})


def agent_parity_errors(cap: dict[str, Any]) -> list[str]:
    """An ``effect: project`` capability needs MCP or CLI, or an approved omit.agent_reason."""
    cid = cap.get("id", "<unknown>")
    effect = cap.get("effect")
    if effect not in EFFECTS:
        return [f"{cid}: effect must be one of {sorted(EFFECTS)} (got {effect!r})"]
    surfaces = cap.get("surfaces") or {}
    has_agent = bool(surfaces.get("mcp") or surfaces.get("cli"))
    reason = ((cap.get("omit") or {}).get("agent_reason") or "").strip()
    if has_agent and reason:
        return [f"{cid}: has an MCP or CLI surface, so drop omit.agent_reason"]
    if effect == "project" and not has_agent and not reason:
        return [
            f"{cid}: effect: project needs surfaces.mcp or surfaces.cli "
            "(or an owner-approved omit.agent_reason)"
        ]
    return []


_NOT_GUI_SOURCE = re.compile(r"\.(test|spec|stories|generated)\.|\.d\.ts$|(^|/)(test|__tests__)/")
_GUI_COMMAND_REF = re.compile(r'DocumentCommand\.(\w+)|\btype:\s*"([A-Z]\w*)"')


def _schema_command_types() -> set[str]:
    """Every document command type in the exported command schema."""
    schema = json.loads(DOCUMENT_COMMAND_SCHEMA.read_text(encoding="utf-8"))
    return set(schema["discriminator"]["mapping"])


def gui_document_command_types(schema_types: set[str]) -> set[str]:
    """Document command types named as ``DocumentCommand.<Type>`` or ``type: "<Type>"`` in GUI sources."""
    sent: set[str] = set()
    for path in GUI_SRC.rglob("*.ts*"):
        if path.suffix not in {".ts", ".tsx"} or _NOT_GUI_SOURCE.search(path.as_posix()):
            continue
        for ref, literal in _GUI_COMMAND_REF.findall(path.read_text(encoding="utf-8")):
            sent.add(ref or literal)
    return sent & schema_types


def edit_surface_errors(
    data: dict[str, Any],
    gui_types: set[str],
    schema_types: set[str],
    live_mcp: set[str],
    cli_root: Any,
) -> list[str]:
    """Each GUI-sent command type has an edit-surface entry with resolving MCP and CLI twins, a gap or an exemption."""
    commands: dict[str, dict[str, Any]] = data.get("commands") or {}
    errors = [
        f"edit-surface: GUI sends {t} but contracts/edit-surface.json does not list it"
        for t in sorted(gui_types - set(commands))
    ]
    for name in sorted(commands):
        entry = commands[name]
        if name not in schema_types:
            errors.append(
                f"edit-surface: {name} is not a type in schemas/document-commands.schema.json"
            )
        mcp, cli = entry.get("mcp") or [], entry.get("cli") or []
        errors.extend(
            f"edit-surface: {name} mcp {tool!r} is not a registered tool"
            for tool in mcp
            if tool not in live_mcp
        )
        for cmd in cli:
            problem = _cli_entry_error(cmd, cli_root)
            if problem:
                errors.append(f"edit-surface: {name} cli {cmd!r} {problem}")
        gap, exempt = entry.get("gap"), entry.get("exempt")
        if gap and exempt:
            errors.append(f"edit-surface: {name} is both exempt and a gap")
        elif exempt:
            continue
        elif gap and mcp and cli and not gap.get("partial"):
            errors.append(f"edit-surface: {name} has both mcp and cli, so drop its stale gap")
        elif not gap:
            errors.extend(
                f"edit-surface: {name} has no {surface} and no gap"
                for surface, names in (("mcp", mcp), ("cli", cli))
                if not names
            )
    return errors


def manifest_twin_errors(
    caps: list[dict[str, Any]], without_cli: list[str], without_mcp: list[str]
) -> list[str]:
    """A project GUI row needs MCP and CLI or a listing; a stale listing fails."""
    rows = {c["id"]: c for c in caps}
    errors: list[str] = []
    for surface, listed in (("cli", without_cli), ("mcp", without_mcp)):
        for cid, cap in sorted(rows.items()):
            if not _needs_twins(cap):
                continue
            if not (cap.get("surfaces") or {}).get(surface) and cid not in listed:
                errors.append(
                    f"edit-surface: {cid} is a project GUI row with no {surface}; add one or "
                    f"list it in manifest_rows_without_{surface}"
                )
        for cid in sorted(listed):
            listed_cap = rows.get(cid)
            if listed_cap is None:
                errors.append(
                    f"edit-surface: manifest_rows_without_{surface} lists {cid} "
                    "but no such manifest row exists"
                )
            elif not _needs_twins(listed_cap):
                errors.append(
                    f"edit-surface: manifest_rows_without_{surface} lists {cid} "
                    "but it is not a project GUI row"
                )
            elif (listed_cap.get("surfaces") or {}).get(surface):
                errors.append(
                    f"edit-surface: manifest_rows_without_{surface} lists {cid} "
                    f"but its {surface} surface is set, so drop it"
                )
    return errors


def _needs_twins(cap: dict[str, Any]) -> bool:
    reason = ((cap.get("omit") or {}).get("agent_reason") or "").strip()
    return (
        cap.get("effect") == "project"
        and bool((cap.get("surfaces") or {}).get("gui"))
        and not reason
    )


def registry_errors(gui_types: set[str], schema_types: set[str]) -> list[str]:
    """Each document command type has one registry entry, and its GUI decision agrees with the GUI sources."""
    from podcast_mcp.services.document_sync import COMMANDS, gui_named_types

    errors = [
        f"registry: {t} is in schemas/document-commands.schema.json but has no registry entry"
        for t in sorted(schema_types - set(COMMANDS))
    ]
    errors.extend(
        f"registry: {t} is not a type in schemas/document-commands.schema.json"
        for t in sorted(set(COMMANDS) - schema_types)
    )
    named_types = gui_named_types()
    for t in sorted(COMMANDS):
        sent, named = t in gui_types, t in named_types
        if sent and not named:
            errors.append(f"registry: GUI sends {t} but its gui decision is not named(...)")
        elif named and not sent:
            errors.append(f"registry: {t} gui is named(...) but no GUI source sends it; exempt it")
    return errors


def edit_surface_data() -> dict[str, Any]:
    """contracts/edit-surface.json plus the per-command decisions the registry holds."""
    from podcast_mcp.services.document_sync import edit_surface_commands

    data = json.loads(EDIT_SURFACE.read_text(encoding="utf-8"))
    return {**data, "commands": edit_surface_commands()}


def _edit_surface_file_errors(
    caps: list[dict[str, Any]], live_mcp: set[str], cli_root: Any
) -> list[str]:
    """Check the registry against the GUI, then run the per-command and row rules on its decisions."""
    if not EDIT_SURFACE.is_file():
        return [f"missing {EDIT_SURFACE.relative_to(ROOT)}"]
    data = edit_surface_data()
    try:
        import jsonschema

        jsonschema.validate(data, json.loads(EDIT_SURFACE_SCHEMA.read_text(encoding="utf-8")))
    except ImportError:
        pass
    except Exception as exc:
        return [f"edit-surface schema: {exc}"]
    schema_types = _schema_command_types()
    gui_types = gui_document_command_types(schema_types)
    errors = registry_errors(gui_types, schema_types)
    errors.extend(edit_surface_errors(data, gui_types, schema_types, live_mcp, cli_root))
    errors.extend(
        manifest_twin_errors(
            caps, data["manifest_rows_without_cli"], data["manifest_rows_without_mcp"]
        )
    )
    return errors


def _mcp_profile_errors(data: dict[str, Any], live_mcp: set[str]) -> list[str]:
    from podcast_mcp.services.remote_mcp import ALL_GUEST_TOOLS
    from podcast_mcp.util.mcp_profiles import (
        DEFAULT_MCP_PROFILE,
        MCP_PROFILE_NAMES,
        MCP_PROFILE_TOOL_CAP,
        MCP_PROFILES,
    )

    errors: list[str] = []
    block = data.get("mcp_profiles")
    if not isinstance(block, dict):
        return ["manifest missing mcp_profiles block"]
    if block.get("tool_cap") != MCP_PROFILE_TOOL_CAP:
        errors.append(f"mcp_profiles.tool_cap={block.get('tool_cap')!r} != {MCP_PROFILE_TOOL_CAP}")
    if block.get("default_profile") != DEFAULT_MCP_PROFILE:
        errors.append(
            f"mcp_profiles.default_profile={block.get('default_profile')!r} != {DEFAULT_MCP_PROFILE!r}"
        )
    profiles = block.get("profiles")
    if not isinstance(profiles, dict):
        return [*errors, "mcp_profiles.profiles must be an object"]
    if set(profiles) != set(MCP_PROFILE_NAMES):
        errors.append(
            f"mcp_profiles.profiles keys {sorted(profiles)} != {sorted(MCP_PROFILE_NAMES)}"
        )
    for name, spec in MCP_PROFILES.items():
        entry = profiles.get(name)
        if not isinstance(entry, dict):
            continue
        expected_host = sorted(spec.host_tools) if spec.host_tools is not None else None
        expected_remote = sorted(spec.remote_tools) if spec.remote_tools is not None else None
        if entry.get("description") != spec.description:
            errors.append(f"mcp_profiles.{name}.description out of sync with util/mcp_profiles.py")
        if entry.get("host_tools") != expected_host:
            errors.append(f"mcp_profiles.{name}.host_tools out of sync with util/mcp_profiles.py")
        if entry.get("remote_tools") != expected_remote:
            errors.append(f"mcp_profiles.{name}.remote_tools out of sync with util/mcp_profiles.py")
        if spec.host_tools is not None:
            unknown = sorted(spec.host_tools - live_mcp)
            if unknown:
                errors.append(f"mcp_profiles.{name}.host_tools unknown: {unknown}")
            if len(spec.host_tools) > MCP_PROFILE_TOOL_CAP:
                errors.append(
                    f"mcp_profiles.{name} host count {len(spec.host_tools)} > {MCP_PROFILE_TOOL_CAP}"
                )
        if spec.remote_tools is not None:
            unknown_r = sorted(spec.remote_tools - ALL_GUEST_TOOLS)
            if unknown_r:
                errors.append(f"mcp_profiles.{name}.remote_tools unknown: {unknown_r}")
            if len(spec.remote_tools) > MCP_PROFILE_TOOL_CAP:
                errors.append(
                    f"mcp_profiles.{name} remote count {len(spec.remote_tools)} > {MCP_PROFILE_TOOL_CAP}"
                )
    errors.extend(_mcp_setup_table_errors())
    return errors


def _mcp_setup_table_errors() -> list[str]:
    from podcast_mcp.util.mcp_profiles import MCP_PROFILES

    text = (ROOT / "docs" / "mcp-setup.md").read_text(encoding="utf-8")
    rows = {
        m[1]: (int(m[2]), int(m[3]))
        for m in re.finditer(r"^\| `(\w+)` \| (\d+) \| (\d+) \|", text, re.M)
    }
    errors: list[str] = []
    for name, spec in MCP_PROFILES.items():
        if spec.host_tools is None or spec.remote_tools is None:
            continue
        live = (len(spec.host_tools), len(spec.remote_tools))
        if rows.get(name) != live:
            errors.append(f"docs/mcp-setup.md profile row {name}={rows.get(name)} != live {live}")
    return errors


def main() -> int:
    errors: list[str] = []
    if not MANIFEST.is_file():
        print(f"missing {MANIFEST}", file=sys.stderr)
        return 1
    data = json.loads(MANIFEST.read_text(encoding="utf-8"))

    if SCHEMA.is_file():
        try:
            import jsonschema

            schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
            jsonschema.validate(data, schema)
        except ImportError:
            pass
        except Exception as exc:
            errors.append(f"schema: {exc}")

    caps = data.get("capabilities") or []
    hub_skills = set(data.get("hub_skills") or [])
    untracked = set(data.get("untracked_mcp") or [])
    errors.extend(
        touch_errors(
            caps,
            json.loads(SCHEMA.read_text(encoding="utf-8")) if SCHEMA.is_file() else None,
        )
    )

    cmd_in_manifest: set[str] = set()
    keymap_in_manifest: dict[str, str] = {}
    mcp_in_manifest: set[str] = set()
    skills_in_manifest: set[str] = set()

    cli_root = _cli_root()
    for cap in caps:
        cid = cap.get("id", "<unknown>")
        surfaces = cap.get("surfaces") or {}
        omit = cap.get("omit") or {}
        cmd = surfaces.get("command")
        if cmd:
            if cmd in cmd_in_manifest:
                errors.append(f"duplicate command {cmd} ({cid})")
            cmd_in_manifest.add(cmd)
        kb = surfaces.get("keyboard")
        if kb and cmd:
            keymap_in_manifest[cmd] = str(kb)
        if cap.get("industry_standard_key") and not kb:
            errors.append(f"{cid}: industry_standard_key requires surfaces.keyboard")
        if surfaces.get("gui") and not cmd:
            errors.append(f"{cid}: surfaces.gui requires surfaces.command")
        errors.extend(agent_parity_errors(cap))
        if surfaces.get("gui"):
            tip = (cap.get("tooltip") or "").strip()
            if not tip:
                errors.append(f"{cid}: surfaces.gui requires non-empty tooltip")
            if cap.get("toggle") and not (cap.get("tooltip_pressed") or "").strip():
                errors.append(f"{cid}: toggle capabilities require tooltip_pressed")
            errors.extend(presence_errors(cap))
        errors.extend(mcp_surface_errors(cap))
        errors.extend(cli_surface_errors(cap, cli_root))
        mcp_in_manifest.update(_as_list(surfaces.get("mcp")))
        for sk in _as_list(surfaces.get("skill")):
            skills_in_manifest.add(sk)
        if kb is None and not omit.get("keyboard_reason") and cmd:
            live_km = _keymap_chords()
            if cmd not in live_km:
                errors.append(f"{cid}: unkeyed command needs omit.keyboard_reason")

    live_cmds = _command_ids()
    live_km = _keymap_chords()
    live_mcp = _mcp_tools()
    try:
        live_skills = _skills()
    except ValueError as exc:
        errors.append(str(exc))
        live_skills = set()

    for cmd in sorted(live_cmds - cmd_in_manifest):
        errors.append(f"COMMANDS id missing from manifest: {cmd}")
    for cmd in sorted(cmd_in_manifest - live_cmds):
        errors.append(f"manifest command not in COMMANDS: {cmd}")

    for cmd, chord in live_km.items():
        if cmd not in cmd_in_manifest:
            errors.append(f"KEYMAP id {cmd} has no manifest command row")
            continue
        declared = keymap_in_manifest.get(cmd)
        if not declared:
            errors.append(f"KEYMAP id {cmd} missing surfaces.keyboard in manifest")
        elif declared != chord:
            errors.append(f"keyboard mismatch for {cmd}: manifest={declared!r} keymap={chord!r}")

    for cmd in sorted(_keyless_keymap_ids()):
        if cmd in keymap_in_manifest:
            errors.append(
                f"KEYMAP id {cmd} has no keys but manifest surfaces.keyboard is "
                f"{keymap_in_manifest[cmd]!r}"
            )

    for tool in sorted(live_mcp - mcp_in_manifest - untracked):
        errors.append(f"MCP tool missing from manifest: {tool}")
    for tool in sorted(mcp_in_manifest - live_mcp):
        errors.append(f"manifest mcp not registered: {tool}")

    covered_skills = skills_in_manifest | hub_skills
    for sk in sorted(live_skills - covered_skills):
        errors.append(f"skill missing from manifest/hub_skills: {sk}")
    for sk in sorted(hub_skills - live_skills):
        errors.append(f"hub_skills entry not found: {sk}")

    errors.extend(_mcp_profile_errors(data, live_mcp))
    errors.extend(_edit_surface_file_errors(caps, live_mcp, cli_root))

    if errors:
        print(f"capabilities-check: {len(errors)} issue(s)", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1
    print(
        "capabilities-check OK "
        f"({len(live_cmds)} commands, {len(live_km)} keys, "
        f"{len(live_mcp)} mcp, {len(live_skills)} skills)"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
