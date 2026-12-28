#!/usr/bin/env python3
"""Render the store classification table in docs/persistence.md from contracts/persistent-stores.json."""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
CONTRACT = ROOT / "contracts" / "persistent-stores.json"
DOC = ROOT / "docs" / "persistence.md"
BEGIN = "<!-- BEGIN generated: persistent-stores (scripts/export_persistent_stores.py) -->"
END = "<!-- END generated: persistent-stores -->"

INTRO = """\
Generated from `contracts/persistent-stores.json`; edit the contract and run
`uv run python scripts/export_persistent_stores.py`. `tests/test_persistent_store_catalog.py` fails
when the source names a store the contract does not list. **Role** is `authoritative` when losing
the store loses a decision or data nothing else holds, and `derived` when it is rebuilt from
other stores. A host log, counter or report queue that nothing rebuilds is `authoritative`.
**Deletable** means deleting it loses no editorial data (a gate resets to pending). The two are
independent: a derived store is always deletable, and an authoritative store is deletable only when
losing it merely resets a gate or proposal, or drops this machine's own records that no editorial
step reads back (preferences, logs, counters, unsent diagnostics reports), never an editorial
decision, a frozen artifact or a record the relay serves to others.
**Duplicate** is `copy_relocated_workspace` with `WORKSPACE_COPY_IGNORE` (`artifacts`, `history`,
`_build`, `.git` at any depth) plus the files in `WORKSPACE_COPY_KEEP` and the de-bleed and gate-fill
file that each track plays (`WORKSPACE_COPY_TRACK_FILES`); **Move** renames the whole folder, so every project path travels
and only the host stores that name a workspace are repointed. The golden-ear scratch copy is a
third copier: a duplicate plus `artifacts/premix.wav`, `premix.hash` and
`transcript_refine_status.json` (rows marked in **Notes**). Host paths start with a
root in angle brackets: `<config>`, `<state>`, `<cache>` and `<log>` are the
[Data roots](#data-roots); `<relay>`, `<backup>` and `<tauri-config>` are the relay's, the
registry backup's and the desktop app's own folders."""


def _yes(value: Any) -> str:
    return value if isinstance(value, str) else "yes" if value else "no"


def _cell(text: str) -> str:
    return text.replace("|", "\\|")


def render(contract: dict[str, Any]) -> str:
    lines = [
        "| Store | Scope | Paths | Owner | Role | Deletable | Duplicate | Move | Notes |",
        "|-------|-------|-------|-------|------|-----------|-----------|------|-------|",
    ]
    for row in contract["stores"]:
        paths = "<br>".join(f"`{_cell(path)}`" for path in row["paths"])
        owner = row["owner"].removeprefix("src/podcast_mcp/")
        note = row["note"] + (" Golden-ear copies it." if row.get("golden_ear") else "")
        lines.append(
            f"| `{row['id']}` | {row['scope']} | {paths} | `{owner}` | {row['role']} | "
            f"{_yes(row['deletable'])} | {_yes(row['copied_on_duplicate'])} | "
            f"{_yes(row['copied_on_move'])} | {_cell(note)} |"
        )
    return "\n".join([BEGIN, "", INTRO, "", *lines, "", END])


def splice(doc: str, block: str) -> str:
    if BEGIN in doc:
        head, rest = doc.split(BEGIN, 1)
        return head + block + rest.split(END, 1)[1]
    marker = "\n## Data roots\n"
    head, tail = doc.split(marker, 1)
    return f"{head.rstrip()}\n\n### Store classification\n\n{block}\n{marker}{tail}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    contract = json.loads(CONTRACT.read_text(encoding="utf-8"))
    current = DOC.read_text(encoding="utf-8")
    updated = splice(current, render(contract))
    if args.check:
        if updated != current:
            print("docs/persistence.md store classification is out of date", flush=True)
            print("Run: uv run python scripts/export_persistent_stores.py", flush=True)
            return 1
        print("store classification up to date")
        return 0
    DOC.write_text(updated, encoding="utf-8")
    print(f"wrote {DOC}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
