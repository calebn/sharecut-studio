"""Run one command beside a fake bucket that the command's relay config points at."""

from __future__ import annotations

import argparse
import signal
import subprocess
from collections.abc import Sequence
from pathlib import Path

from tests.fake_s3_server import BUCKET, FakeS3Server, write_relay_config


def main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dir", type=Path, required=True, help="where relay.yaml is written")
    parser.add_argument("--origin", required=True, help="the page origin the bucket allows")
    parser.add_argument("command", nargs=argparse.REMAINDER, help="-- then the command to run")
    args = parser.parse_args(argv)
    command = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not command:
        parser.error("a command is required after --")
    with FakeS3Server(browser_origin=args.origin) as bucket:
        write_relay_config(args.dir, bucket.endpoint_url, BUCKET, args.origin)
        child = subprocess.Popen(command)
        for forwarded in (signal.SIGINT, signal.SIGTERM):
            signal.signal(forwarded, lambda number, _frame: child.send_signal(number))
        code = child.wait()
    return code if code >= 0 else 128 - code


if __name__ == "__main__":
    raise SystemExit(main())
