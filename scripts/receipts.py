#!/usr/bin/env python3
"""Self-attested receipts and a local merge gate for lanes that have no Claude tooling.

One hash-chained ledger per issue lives in the git common dir, shared by every worktree
of a clone and never committed. Anyone with write access to the clone can forge or delete
it, so the check is local and advisory. `gh` is called with GET requests only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import subprocess
import sys
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import asdict, dataclass, replace
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

_REPO = str(Path(__file__).resolve().parents[1])
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from scripts import branches

fcntl: Any
msvcrt: Any
try:
    import fcntl
except ImportError:
    fcntl = None
try:
    import msvcrt
except ImportError:
    msvcrt = None

PLAYBOOKS: dict[str, tuple[str, ...]] = {
    "feature": (
        "claim",
        "bound",
        "how",
        "architect|arena",
        "implement",
        "self-proof",
        "deslop",
        "no-comments",
        "interrogate",
        "ui-proof?",
        "lab?",
        "swarm",
    ),
    "bug-fix": (
        "claim",
        "bound",
        "how",
        "reproduce",
        "architect|arena",
        "red-test",
        "implement",
        "self-proof",
        "deslop",
        "no-comments",
        "interrogate",
        "ui-proof?",
        "lab?",
        "swarm",
    ),
    "refactoring": (
        "claim",
        "bound",
        "how",
        "pin",
        "architect|arena",
        "implement",
        "equivalence",
        "deslop",
        "no-comments",
        "interrogate",
        "lab?",
        "swarm",
    ),
    "perf-issue": (
        "claim",
        "bound",
        "baseline",
        "how",
        "architect|arena",
        "implement",
        "post-fix",
        "deslop",
        "no-comments",
        "interrogate",
        "lab?",
        "swarm",
    ),
}
LANES = ("gates", "live", "regression", "audit")
RESULTS = ("PASS", "PASS+NOTES", "FAIL", "ERROR")
PASSING = ("PASS", "PASS+NOTES")
SKIPPABLE = frozenset({"lab", "ui-proof"})
IMPL_EXCLUDED = frozenset({"deslop", "no-comments", "interrogate", "architect", "arena"})
RESERVED_STEPS = ("claim", "gate")
MIN_AUDIT_FOCI = 2
MIN_SKIP_REASON = 12
GENESIS = "GENESIS"
SUBPROCESS_TIMEOUT = 120
SKIP_PREFIX = "skipped:"
SKIP_RESULT = re.compile(rf"(?i)skipped: \S.{{{MIN_SKIP_REASON - 1},}}")
CHECK_RUNS_JQ = '.check_runs[]|[.id,.name,.status,(.conclusion//""),(.app.slug//"")]|@tsv'
CHECK_APP = "github-actions"
EVIDENCE_REF = re.compile(r"commit:[0-9a-f]{7,40}|pr:\d+|https://github\.com/\S+")
BLOB_NAME = re.compile(r"[0-9a-f]{64}")
USERINFO = re.compile(r"(?<=://)[^/@\s]*@")
ORIGIN_REPO = re.compile(
    r"(?:(?:https?|ssh|git)://(?:[^/@]*@)?|[^/@:]+@)?github\.com[:/]([^/]+/[^/]+?)(?:\.git)?/?"
)


class Refusal(Exception):
    def __init__(self, reasons: list[str]) -> None:
        super().__init__("; ".join(reasons))
        self.reasons = reasons


class AlreadyClaimed(Exception):
    pass


class UsageError(Exception):
    pass


@dataclass(frozen=True)
class Evidence:
    ref: str
    sha256: str | None


@dataclass(frozen=True)
class Row:
    n: int
    ts: str
    kind: str
    name: str
    focus: str
    agent: str
    head: str | None
    result: str
    evidence: Evidence | None
    prev: str
    hash: str


@dataclass(frozen=True)
class Draft:
    kind: str
    name: str
    agent: str
    result: str
    focus: str = ""
    head: str | None = None
    evidence: Evidence | None = None


def agent_key(agent: str) -> str:
    return re.sub(r"[^a-z0-9]", "", agent.lower())


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def normalised_digest(data: bytes) -> str:
    return digest(" ".join(data.decode("utf-8", "replace").split()).encode())


def parse_row(line: bytes) -> Row:
    raw = json.loads(line)
    evidence = raw.pop("evidence")
    row = Row(evidence=Evidence(**evidence) if evidence else None, **raw)
    texts = (row.ts, row.kind, row.name, row.focus, row.agent, row.result, row.prev, row.hash)
    sha = row.evidence.sha256 if row.evidence else None
    if (
        type(row.n) is not int
        or not all(isinstance(t, str) for t in texts)
        or not (row.head is None or isinstance(row.head, str))
        or not (evidence is None or isinstance(evidence, dict))
        or (row.evidence is not None and not isinstance(row.evidence.ref, str))
        or not (sha is None or (isinstance(sha, str) and BLOB_NAME.fullmatch(sha)))
    ):
        raise TypeError("row field has the wrong type")
    return row


def row_hash(row: Row) -> str:
    body = {k: v for k, v in asdict(row).items() if k != "hash"}
    text = json.dumps(body, sort_keys=True, separators=(",", ":"))
    return digest(f"{row.prev}\n{text}".encode())


def now() -> str:
    return datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%S.%fZ")


def redact(text: str) -> str:
    """Drop `user:token@` from URLs so credentials never reach an error message."""
    return USERINFO.sub("", text)


def git(*args: str) -> str:
    try:
        proc = subprocess.run(
            ["git", *args], capture_output=True, text=True, check=False, timeout=SUBPROCESS_TIMEOUT
        )
    except FileNotFoundError as err:
        raise UsageError("git not found on PATH") from err
    except subprocess.TimeoutExpired as err:
        raise UsageError(f"git {' '.join(args)} timed out") from err
    if proc.returncode:
        raise UsageError(f"git {' '.join(args)} failed: {redact(proc.stderr.strip())}")
    return proc.stdout.strip()


@dataclass(frozen=True)
class Ledger:
    issue: int
    root: Path

    @property
    def jsonl(self) -> Path:
        return self.root / f"{self.issue}.jsonl"

    @property
    def lock(self) -> Path:
        return self.root / f"{self.issue}.lock"

    def blob(self, sha256: str) -> Path:
        return self.root / str(self.issue) / sha256

    def output_digest(self, row: Row) -> str | None:
        if row.evidence is None or row.evidence.sha256 is None:
            return None
        blob = self.blob(row.evidence.sha256)
        return normalised_digest(blob.read_bytes()) if blob.is_file() else None

    def exists(self) -> bool:
        return self.jsonl.exists()

    def read(self) -> tuple[list[Row], list[str]]:
        rows: list[Row] = []
        problems: list[str] = []
        if not self.exists():
            return rows, problems
        prev, prev_ts = GENESIS, ""
        for i, line in enumerate(self.jsonl.read_bytes().splitlines(), 1):
            try:
                row = parse_row(line)
            except (ValueError, TypeError, KeyError, AttributeError):
                problems.append(f"line {i}: unparseable")
                break
            problems.extend(self._row_problems(row, i, prev, prev_ts))
            rows.append(row)
            prev, prev_ts = row.hash, row.ts
        return rows, problems

    def _row_problems(self, row: Row, i: int, prev: str, prev_ts: str) -> list[str]:
        found = []
        if row.n != i:
            found.append(f"row {i}: n is {row.n}, expected {i}")
        if row.prev != prev:
            found.append(f"row {i}: prev does not match row {i - 1}")
        if row.hash != row_hash(row):
            found.append(f"row {i}: hash mismatch, row was edited")
        if row.ts < prev_ts:
            found.append(f"row {i}: ts is earlier than row {i - 1}")
        sha = row.evidence.sha256 if row.evidence else None
        if row.kind == "lane" and sha is None:
            found.append(f"row {i}: lane row has no evidence file")
        if sha:
            blob = self.blob(sha)
            if not blob.is_file():
                found.append(f"row {i}: evidence file {sha} is missing")
            elif digest(blob.read_bytes()) != sha:
                found.append(f"row {i}: evidence file {sha} changed")
        return found

    def audit(self) -> tuple[list[Row], list[str]]:
        rows, problems = self.read()
        if not self.exists():
            problems.insert(0, f"no ledger for issue {self.issue}")
        named = {r.evidence.sha256 for r in rows if r.evidence}
        folder = self.blob("")
        stored = sorted(p.name for p in folder.iterdir()) if folder.is_dir() else []
        problems.extend(
            f"evidence blob {name} has no row (a removed row?)"
            for name in stored
            if BLOB_NAME.fullmatch(name) and name not in named
        )
        return rows, problems

    def store(self, source: Path, data: bytes | None = None) -> Evidence:
        data = source.read_bytes() if data is None else data
        sha = digest(data)
        blob = self.blob(sha)
        if not blob.is_file() or digest(blob.read_bytes()) != sha:
            blob.parent.mkdir(parents=True, exist_ok=True)
            tmp = blob.with_name(f"{sha}.tmp")
            with tmp.open("wb") as out:
                out.write(data)
                out.flush()
                os.fsync(out.fileno())
            os.replace(tmp, blob)
        return Evidence(ref=str(source), sha256=sha)


def open_ledger(issue: int) -> Ledger:
    common = Path(git("rev-parse", "--git-common-dir"))
    return Ledger(issue, (common if common.is_absolute() else Path.cwd() / common) / "receipts")


@contextmanager
def locked(path: Path) -> Iterator[None]:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a+b") as handle:
        if fcntl is not None:
            fcntl.flock(handle, fcntl.LOCK_EX)
        elif msvcrt is not None:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_LOCK, 1)
        else:
            raise UsageError("no file locking available here; refusing to write unlocked")
        yield


def append(ledger: Ledger, build: Callable[[list[Row]], Draft]) -> Row:
    """Append the row `build` returns under the lock; `build` may raise Refusal."""
    with locked(ledger.lock):
        rows, problems = ledger.read()
        if problems:
            raise Refusal([f"ledger is broken, not appending: {p}" for p in problems])
        draft = build(rows)
        prev = rows[-1].hash if rows else GENESIS
        unsealed = Row(
            n=len(rows) + 1,
            ts=max(now(), rows[-1].ts) if rows else now(),
            kind=draft.kind,
            name=draft.name,
            focus=draft.focus,
            agent=draft.agent,
            head=draft.head,
            result=draft.result,
            evidence=draft.evidence,
            prev=prev,
            hash="",
        )
        row = replace(unsealed, hash=row_hash(unsealed))
        lines = [json.dumps(asdict(r), sort_keys=True) for r in [*rows, row]]
        tmp = ledger.jsonl.with_name(ledger.jsonl.name + ".tmp")
        with tmp.open("w", encoding="utf-8") as out:
            out.write("\n".join(lines) + "\n")
            out.flush()
            os.fsync(out.fileno())
        os.replace(tmp, ledger.jsonl)
        return row


def non_empty_file(path: Path) -> bool:
    return path.is_file() and path.stat().st_size > 0


def resolve_evidence(ledger: Ledger, ref: str) -> Evidence:
    if EVIDENCE_REF.fullmatch(ref):
        return Evidence(ref=ref, sha256=None)
    path = Path(ref)
    if not non_empty_file(path):
        raise Refusal(
            [f"evidence {ref} is not a non-empty file, commit:<sha>, pr:<n> or github URL"]
        )
    return ledger.store(path)


def agent_reasons(agent: str) -> list[str]:
    return [] if agent_key(agent) else [f"agent id {agent!r} has no letters or digits"]


def skip_reasons(name: str, result: str) -> list[str]:
    text = result.strip()
    if not text.lower().startswith(SKIP_PREFIX):
        return []
    if name not in SKIPPABLE:
        return [f"step {name} may not be skipped"]
    if not SKIP_RESULT.match(text):
        return [f"skip of {name} needs a reason of at least {MIN_SKIP_REASON} characters"]
    return []


def require_claim(rows: list[Row]) -> str:
    if not rows or rows[0].kind != "claim":
        raise Refusal(["row 1 must be a claim; run `claim` first"])
    return rows[0].name


def implementers(rows: list[Row]) -> set[str]:
    return {agent_key(r.agent) for r in rows if r.kind == "step" and r.name == "implement"}


def reviewers(rows: list[Row]) -> set[str]:
    return {agent_key(r.agent) for r in rows if r.kind == "step" and r.name in IMPL_EXCLUDED}


def missing_steps(rows: list[Row], playbook: str, before: int) -> list[str]:
    missing = []
    for spec in PLAYBOOKS[playbook]:
        if spec == "claim" or spec.endswith("?") or "swarm" in spec:
            continue
        names = spec.split("|")
        if not any(r.kind == "step" and r.name in names and r.n < before for r in rows):
            missing.append(spec)
    return missing


def lane_reasons(ledger: Ledger, rows: list[Row], head: str) -> list[str]:
    at_head = [r for r in rows if r.kind == "lane" and r.head == head]
    reasons = [
        f"FAIL at head: {r.name}/{r.focus} (row {r.n})" for r in at_head if r.result == "FAIL"
    ]
    for lane in LANES:
        latest: dict[str, Row] = {}
        for r in at_head:
            if r.name == lane:
                latest[r.focus.strip().lower()] = r
        if not latest:
            reasons.append(f"no {lane} lane at head")
        elif lane == "audit" and len(latest) < MIN_AUDIT_FOCI:
            reasons.append(
                f"audit needs {MIN_AUDIT_FOCI} distinct focus values, found {len(latest)}"
            )
        reasons.extend(
            f"{lane}/{r.focus} latest result is {r.result} (row {r.n})"
            for r in latest.values()
            if r.result not in PASSING and r.result != "FAIL"
        )
    seen: dict[str, Row] = {}
    for r in at_head:
        if (first := seen.setdefault(agent_key(r.agent), r)) is not r:
            reasons.append(f"agent {r.agent} has lane rows {first.n} and {r.n} at head")
    outputs: dict[str, Row] = {}
    for r in at_head:
        if (out := ledger.output_digest(r)) is None:
            continue
        if (first := outputs.setdefault(out, r)) is not r:
            reasons.append(f"lane rows {first.n} and {r.n} have the same output")
    return reasons


def local_reasons(ledger: Ledger, rows: list[Row], problems: list[str], head: str) -> list[str]:
    """Every gate rule that needs only the ledger, so it can run again on locked rows."""
    reasons = list(problems)
    if not rows or rows[0].kind != "claim" or rows[0].name not in PLAYBOOKS:
        reasons.append("row 1 is not a claim with a known playbook")
        return reasons
    lane_starts = [r.n for r in rows if r.kind == "lane" and r.head == head]
    reasons.extend(
        f"missing step: {spec}"
        for spec in missing_steps(rows, rows[0].name, min(lane_starts, default=len(rows) + 1))
    )
    for r in rows:
        if r.kind == "step":
            reasons.extend(skip_reasons(r.name, r.result))
    built = [r.n for r in rows if r.kind == "step" and r.name == "implement"]
    for need in ("deslop", "no-comments"):
        done = [r.n for r in rows if r.kind == "step" and r.name == need]
        if built and done and max(done) < min(built):
            reasons.append(f"every {need} row comes before the implement row")
    impl, reviewing = implementers(rows), reviewers(rows)
    for r in rows:
        key = agent_key(r.agent)
        if r.kind == "lane" and key in impl:
            reasons.append(f"implementer {r.agent} also ran lane {r.name}/{r.focus}")
        elif r.kind == "lane" and key in reviewing:
            reasons.append(f"reviewer {r.agent} also ran lane {r.name}/{r.focus}")
        elif r.kind == "step" and r.name in IMPL_EXCLUDED and key in impl:
            reasons.append(f"implementer {r.agent} also logged step {r.name}")
    return reasons + lane_reasons(ledger, rows, head)


def gh_get(*args: str) -> str:
    try:
        proc = subprocess.run(
            ["gh", "api", *args],
            capture_output=True,
            text=True,
            check=False,
            timeout=SUBPROCESS_TIMEOUT,
        )
    except FileNotFoundError as err:
        raise UsageError("gh not found on PATH") from err
    except subprocess.TimeoutExpired as err:
        raise UsageError(f"gh api {args[0]} timed out") from err
    if proc.returncode:
        raise UsageError(f"gh api {args[0]} failed: {proc.stderr.strip()}")
    return proc.stdout


def pr_reasons(repo: str, pr: int, head: str, base: str) -> list[str]:
    try:
        data = json.loads(gh_get(f"repos/{repo}/pulls/{pr}"))
        state, draft, merged, sha, base_ref = (
            data["state"],
            data["draft"],
            data["merged"],
            data["head"]["sha"],
            data["base"]["ref"],
        )
    except (ValueError, KeyError, TypeError) as err:
        raise UsageError(f"unexpected pull request response for #{pr}: {err!r}") from err
    reasons = []
    if state != "open":
        reasons.append(f"PR #{pr} is {state}, not open")
    if draft is not False:
        reasons.append(f"PR #{pr} is a draft")
    if merged is not False:
        reasons.append(f"PR #{pr} is already merged")
    if sha != head:
        reasons.append(f"PR #{pr} head is {sha}, not {head}")
    if base_ref != base:
        reasons.append(f"PR #{pr} targets {base_ref}, not {base}")
    return reasons


def check_reasons(repo: str, head: str, required: tuple[str, ...]) -> list[str]:
    if not required:
        return ["no required_jobs are configured, so no check can be required"]
    out = gh_get(f"repos/{repo}/commits/{head}/check-runs", "--paginate", "--jq", CHECK_RUNS_JQ)
    runs: dict[str, tuple[int, str, str]] = {}
    for line in out.splitlines():
        fields = line.split("\t")
        if len(fields) != 5 or not fields[0].isdigit():
            raise UsageError(f"unexpected check-run line: {line!r}")
        run_id, name, status, conclusion, app = fields
        if app == CHECK_APP and int(run_id) > runs.get(name, (-1, "", ""))[0]:
            runs[name] = (int(run_id), status, conclusion)
    reasons = []
    for job in required:
        _, status, conclusion = runs.get(job, (0, "missing", ""))
        state = conclusion if status == "completed" else status
        if state != "success":
            reasons.append(f"required check {job} is {state}")
    return reasons


def origin_repo() -> str:
    url = git("remote", "get-url", "origin")
    match = ORIGIN_REPO.fullmatch(url)
    if match is None:
        raise UsageError(f"cannot read OWNER/NAME from origin {redact(url)}; pass --repo")
    return match.group(1)


def cmd_claim(args: argparse.Namespace) -> int:
    if args.playbook not in PLAYBOOKS:
        raise UsageError(f"unknown playbook {args.playbook}; known: {', '.join(PLAYBOOKS)}")

    def build(rows: list[Row]) -> Draft:
        if reasons := agent_reasons(args.agent):
            raise Refusal(reasons)
        if rows:
            if rows[0].kind == "claim" and rows[0].name == args.playbook:
                raise AlreadyClaimed
            raise Refusal(
                [
                    f"issue {args.issue} row 1 is {rows[0].kind} {rows[0].name}, not claim {args.playbook}"
                ]
            )
        return Draft("claim", args.playbook, args.agent, f"playbook={args.playbook}")

    try:
        append(open_ledger(args.issue), build)
    except AlreadyClaimed:
        print(f"issue {args.issue} is already claimed as {args.playbook}")
    else:
        print(f"claimed issue {args.issue} as {args.playbook}")
    return 0


def cmd_step(args: argparse.Namespace) -> int:
    ledger = open_ledger(args.issue)

    def build(rows: list[Row]) -> Draft:
        require_claim(rows)
        reasons = agent_reasons(args.agent) + skip_reasons(args.name, args.result)
        if args.name in RESERVED_STEPS:
            reasons.append(f"step name {args.name} is reserved")
        if reasons:
            raise Refusal(reasons)
        evidence = resolve_evidence(ledger, args.evidence)
        return Draft("step", args.name, args.agent, args.result, head=args.head, evidence=evidence)

    row = append(ledger, build)
    print(f"row {row.n}: step {args.name}")
    return 0


def cmd_lane(args: argparse.Namespace) -> int:
    ledger = open_ledger(args.issue)

    def build(rows: list[Row]) -> Draft:
        playbook = require_claim(rows)
        reasons = agent_reasons(args.agent)
        if not args.focus.strip():
            reasons.append("focus is required")
        key = agent_key(args.agent)
        if key in implementers(rows):
            reasons.append(f"agent {args.agent} implemented this issue and may not run a lane")
        elif key in reviewers(rows):
            reasons.append(f"agent {args.agent} reviewed this issue and may not run a lane")
        elsewhere = [
            r for r in rows if r.head not in (None, args.head) and agent_key(r.agent) == key
        ]
        if elsewhere:
            reasons.append(
                f"agent {args.agent} already has row {elsewhere[0].n} at head {elsewhere[0].head}"
            )
        output = Path(args.output)
        if not non_empty_file(output):
            raise Refusal([*reasons, f"output {args.output} is not a non-empty file"])
        data = output.read_bytes()
        sha = normalised_digest(data)
        reasons.extend(
            f"output duplicates row {r.n} ({r.name}/{r.focus}) at this head"
            for r in rows
            if r.kind == "lane" and r.head == args.head and ledger.output_digest(r) == sha
        )
        if reasons:
            raise Refusal(reasons)
        if missing := missing_steps(rows, playbook, len(rows) + 1):
            print(f"WARN: steps not yet logged: {', '.join(missing)}", file=sys.stderr)
        return Draft(
            "lane",
            args.lane,
            args.agent,
            args.result,
            focus=args.focus,
            head=args.head,
            evidence=ledger.store(output, data),
        )

    row = append(ledger, build)
    print(f"row {row.n}: lane {args.lane}/{args.focus}")
    return 0


def cmd_verify(args: argparse.Namespace) -> int:
    rows, problems = open_ledger(args.issue).audit()
    if problems:
        raise Refusal(problems)
    print(f"OK: {len(rows)} rows verified")
    return 0


def cmd_show(args: argparse.Namespace) -> int:
    ledger = open_ledger(args.issue)
    rows, problems = ledger.audit()
    for r in rows:
        print(
            f"{r.n:>3}  {r.ts}  {r.kind:<5} {r.name:<14} {r.focus:<12} {r.agent:<16} "
            f"{(r.head or '-')[:8]:<8}  {r.result}"
        )
    lanes = [r.head for r in rows if r.kind == "lane" and r.head]
    reasons = local_reasons(ledger, rows, problems, lanes[-1] if lanes else "")
    print("gate (local checks only): " + ("would pass" if not reasons else "would refuse"))
    for reason in reasons:
        print(f"  {reason}")
    return 0


def cmd_gate(args: argparse.Namespace) -> int:
    ledger = open_ledger(args.issue)
    origin = origin_repo()
    if args.repo and args.repo.lower() != origin.lower():
        raise UsageError(f"--repo {args.repo} is not the origin repo {origin}")
    repo = origin
    config = branches.load()
    required = config.required_jobs
    rows, problems = ledger.audit()
    reasons = local_reasons(ledger, rows, problems, args.head)
    reasons += pr_reasons(repo, args.pr, args.head, config.base)
    reasons += check_reasons(repo, args.head, required)
    if reasons:
        raise Refusal(reasons)

    def build(rows: list[Row]) -> Draft:
        if again := local_reasons(ledger, rows, [], args.head):
            raise Refusal(again)
        return Draft("gate", "gate", "gate", f"PASS tip={rows[-1].hash}", head=args.head)

    row = append(ledger, build)
    print(f"expectedHeadSha={args.head}")
    print(f"required_jobs={','.join(required)}")
    print(f"rows={row.n}")
    return 0


def positive_int(text: str) -> int:
    value = int(text)
    if value < 1:
        raise argparse.ArgumentTypeError("must be a positive number")
    return value


def sha40(text: str) -> str:
    if not re.fullmatch(r"[0-9a-f]{40}", text):
        raise argparse.ArgumentTypeError("must be a 40-character lowercase commit sha")
    return text


def repo_slug(text: str) -> str:
    if not re.fullmatch(r"[\w.-]+/[\w.-]+", text):
        raise argparse.ArgumentTypeError("must look like OWNER/NAME")
    return text


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)

    def command(name: str, handler: Callable[[argparse.Namespace], int]) -> argparse.ArgumentParser:
        p = sub.add_parser(name)
        p.add_argument("issue", type=positive_int, metavar="ISSUE")
        p.set_defaults(handler=handler)
        return p

    claim = command("claim", cmd_claim)
    claim.add_argument("--playbook", required=True)
    claim.add_argument("--agent", required=True)

    step = command("step", cmd_step)
    step.add_argument("name")
    step.add_argument("--agent", required=True)
    step.add_argument("--evidence", required=True)
    step.add_argument("--result", required=True)
    step.add_argument("--head", type=sha40)

    lane = command("lane", cmd_lane)
    lane.add_argument("--head", type=sha40, required=True)
    lane.add_argument("--lane", choices=LANES, required=True)
    lane.add_argument("--focus", required=True)
    lane.add_argument("--agent", required=True)
    lane.add_argument("--result", choices=RESULTS, required=True)
    lane.add_argument("--output", required=True)

    command("verify", cmd_verify)
    command("show", cmd_show)

    gate = command("gate", cmd_gate)
    gate.add_argument("--pr", type=positive_int, required=True)
    gate.add_argument("--head", type=sha40, required=True)
    gate.add_argument("--repo", type=repo_slug)
    return parser


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    try:
        return args.handler(args)
    except Refusal as refusal:
        for reason in refusal.reasons:
            print(f"REFUSE: {reason}", file=sys.stderr)
        return 1
    except (UsageError, OSError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main(sys.argv[1:]))
