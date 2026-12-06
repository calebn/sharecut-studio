"""Opt-in long recording/keeper recovery proof on a disposable local project."""

from __future__ import annotations

import argparse
import json
import os
import sys
import tempfile
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

_REPO = str(Path(__file__).resolve().parents[1])
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)


@contextmanager
def isolated_state(scratch: Path) -> Iterator[None]:
    """Isolate user state before importing any product services."""
    home = scratch / "home"
    home.mkdir()
    overrides: dict[str, str | None] = {
        "HOME": str(home),
        "USERPROFILE": str(home),
        "PODCAST_CONFIG_DIR": str(scratch / "config"),
        "PODCAST_MCP_CACHE": str(scratch / "cache"),
        "PODCAST_SHARE_REGISTRY": str(scratch / "share_registry.sqlite"),
        "PODCAST_SHARE_IDENTITY": str(scratch / "share_identity.sqlite"),
        "PODCAST_WORKSPACE_ROOT": str(scratch / "workspaces"),
        "PODCAST_RELAY_CONFIG": str(scratch / "relay.yaml"),
        "PODCAST_RELAY_URL": None,
        "PODCAST_RELAY_HOST_TOKEN": None,
        "PODCAST_RELAY_HOST_ID": None,
        "PODCAST_MCP_PIPELINE_DEFAULTS": None,
        "HF_HOME": str(scratch / "huggingface"),
    }
    previous = {name: os.environ.get(name) for name in overrides}
    try:
        for name, value in overrides.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value
        yield
    finally:
        for name, value in previous.items():
            if value is None:
                os.environ.pop(name, None)
            else:
                os.environ[name] = value


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--scratch-parent", type=Path, default=None)
    parser.add_argument(
        "--segment-seconds", type=int, default=None, help="Default: 3600 per segment"
    )
    parser.add_argument(
        "--part-seconds", type=float, default=None, help="Default: 30 per upload part"
    )
    args = parser.parse_args(argv)
    output = args.output.resolve()
    if output.exists() or output.is_relative_to(
        Path(__file__).resolve().parents[1] / "tests" / "fixtures"
    ):
        parser.error("Choose a new report path outside committed fixtures")
    try:
        with tempfile.TemporaryDirectory(prefix="record-proof-", dir=args.scratch_parent) as tmp:
            scratch = Path(tmp)
            with isolated_state(scratch):
                from scripts.record_session_proof import (
                    DEFAULT_PART_SECONDS,
                    DEFAULT_SEGMENT_SECONDS,
                    KEEPER_SAMPLE_RATE,
                    run_proof,
                )

                segment_seconds = (
                    args.segment_seconds
                    if args.segment_seconds is not None
                    else DEFAULT_SEGMENT_SECONDS
                )
                part_seconds = (
                    args.part_seconds if args.part_seconds is not None else DEFAULT_PART_SECONDS
                )
                report = run_proof(
                    scratch / "episode", segment_seconds, round(part_seconds * KEEPER_SAMPLE_RATE)
                )
    except Exception as exc:
        report = {
            "complete": False,
            "error": f"{type(exc).__name__}: {exc}",
            "owner_acceptance": False,
        }
    from podcast_mcp.util.atomic_json import write_json_atomic

    write_json_atomic(output, report)
    print(json.dumps(report, indent=2, allow_nan=False))
    return 0 if report["complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
