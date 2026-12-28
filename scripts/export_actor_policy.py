from __future__ import annotations

import argparse
import json
import sys
from dataclasses import asdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUT = ROOT / "contracts" / "actor-policy.json"

_SRC = str(ROOT / "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)


RULE_NAMES = {
    "Hold": "hold",
    "HoldIf": "hold_if",
    "Propose": "propose",
    "Allow": "allow",
    "AllowOwn": "allow_own",
    "Refuse": "refuse",
}
AGENT_REVIEW_OFF = (
    "hold, hold_if and propose read as allow; allow and refuse unchanged; a command with an "
    "agent_off rule reads as that rule; a command with loses reads as hold"
)


def generate() -> str:
    from podcast_mcp.services.document_sync import COMMANDS, policy_matrix

    required = policy_matrix("required")
    off = policy_matrix("off")
    commands: dict[str, dict[str, object]] = {}
    for command_type, spec in COMMANDS.items():
        entry: dict[str, object] = {
            "agent": {"rule": RULE_NAMES[type(spec.agent).__name__], **asdict(spec.agent)},
            "verdicts": {
                cls: verdict.value for (t, cls), verdict in required.items() if t == command_type
            },
            "verdicts_off": {
                cls: verdict.value for (t, cls), verdict in off.items() if t == command_type
            },
        }
        if spec.agent_off is not None:
            entry["agent_off"] = {
                "rule": RULE_NAMES[type(spec.agent_off).__name__],
                **asdict(spec.agent_off),
            }
        if spec.loses is not None:
            entry["loses"] = spec.loses.value
        commands[command_type] = entry
    model = {"agent_review_off": AGENT_REVIEW_OFF, "commands": commands}
    return json.dumps(model, indent=2, sort_keys=True) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    text = generate()
    if args.check:
        if not OUT.exists() or OUT.read_text(encoding="utf-8") != text:
            print(f"actor policy contract out of date: {OUT}", flush=True)
            print("Run: uv run python scripts/export_actor_policy.py", flush=True)
            return 1
        print("actor policy contract up to date")
        return 0
    OUT.write_text(text, encoding="utf-8")
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
