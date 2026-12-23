#!/usr/bin/env python3
"""Promote the base branch to the release branch once its full CI is green.

Usage:
  python3 scripts/promote.py validate [--target main]
  python3 scripts/promote.py push --sha S --target-sha M [--no-push] [--target main]
  python3 scripts/promote.py cleanup

`validate` freezes the base tip S and the target tip M, pushes S to a temporary
`promote/<S12>-<epoch>-<run_id>-<attempt>` branch, dispatches the full CI there and waits for
every run and every required job to succeed. It then hands S and M to `push` as `sha=` and
`target-sha=` lines, on stdout and in `GITHUB_OUTPUT`. It hands over nothing when there is
nothing to push or the run is not green.
`push` checks that the target is still M, fast-forwards it to S with a plain push and dispatches
the storybook deploy. When S equals M it only dispatches the deploy. `--no-push` prints both
instead. It is a separate step because CI can outlast the one-hour life of an installation
token, so the workflow mints a new one between the two.
Both refuse to start from a ref other than the release branch when GITHUB_REF is set, and a
`--target` that is neither the release branch nor starts with `promote-canary`.
While the base branch is the release branch, `validate` is the nightly: the same dispatch, wait
and required-job checks on the branch tip, with nothing to push.
`cleanup` deletes this run's temporary branch and sweeps any created over a day ago, by the epoch in its name.
Needs `GITHUB_REPOSITORY` and a `GITHUB_TOKEN` (or `GH_TOKEN`) the `gh` CLI can use.
`GITHUB_TOKEN` cannot push changes to `.github/workflows/*`. When the fast-forward range touches them
and `PROMOTE_TOKEN` (minted as a GitHub App installation token from `PROMOTE_APP_ID` +
`PROMOTE_APP_PRIVATE_KEY`, with `PROMOTE_TOKEN` / `RELEASE_PLEASE_TOKEN` PAT fallback) is set, it
is used for the temporary-branch push and the final push to the target; every other call keeps
`GITHUB_TOKEN`. A rejected push is reported by branch name with scrubbed stderr diagnostics and exits 1.
"""

from __future__ import annotations

import argparse
import base64
import json
import os
import re
import subprocess
import sys
import time
from collections.abc import Callable, Iterable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol

_REPO = str(Path(__file__).resolve().parents[1])
if _REPO not in sys.path:
    sys.path.insert(0, _REPO)

from scripts import branches

ROOT = Path(__file__).resolve().parent.parent
REMOTE = "origin"
BRANCH_PREFIX = "promote/"
TEST_WORKFLOW = "test.yml"
CI_WORKFLOWS = (
    TEST_WORKFLOW,
    "secret-scan.yml",
    "desktop.yml",
    "registry-backup-windows.yml",
    "storybook.yml",
)
STORYBOOK_WORKFLOW = "storybook.yml"
STALE_SECONDS = 24 * 60 * 60
CANARY_PREFIX = "promote-canary"
GH_TRANSIENT_RETRIES = 4
GH_RETRY_BASE_SEC = 2.0
MAX_POLL_ERRORS = 3


@dataclass(frozen=True)
class Run:
    id: int
    status: str
    conclusion: str | None


@dataclass(frozen=True)
class Job:
    name: str
    conclusion: str | None


class PromoteError(Exception):
    pass


@dataclass(frozen=True)
class Validated:
    """What `validate` hands to `push`: the commit to promote and the target tip it replaces."""

    sha: str
    target_sha: str


class Gh(Protocol):
    def dispatch(self, workflow: str, ref: str, inputs: Mapping[str, str]) -> None: ...

    def runs(self, workflow: str, branch: str, head_sha: str) -> list[Run]: ...

    def jobs(self, run_id: int) -> list[Job]: ...

    def cancel(self, run_id: int) -> None: ...


MIN_SECRET_LENGTH = 8
AUTHORIZATION_HEADER = re.compile(r"(?i)\bauthorization\s*:\s*[^\r\n]+")
_TRANSIENT_GH_ERROR = re.compile(
    r"(?i)"
    r"(?:\bhttp\s+5\d{2}\b"
    r"|502\s+bad\s+gateway"
    r"|503\s+service\s+unavailable"
    r"|504\s+gateway\s+timeout"
    r"|server\s+error\s+\(http\s+5"
    r"|connection\s+reset"
    r"|\beof\b"
    r"|timed\s+out"
    r"|i/o\s+timeout"
    r"|tls\s+handshake\s+timeout"
    r"|temporary\s+failure"
    r"|dial\s+tcp)"
)


def is_transient_gh_error(stderr: str) -> bool:
    """Return True when ``stderr`` looks like a transient GitHub API 5xx or transport error."""
    return _TRANSIENT_GH_ERROR.search(stderr) is not None


@dataclass(frozen=True)
class Clock:
    sleep: Callable[[float], None] = time.sleep
    now: Callable[[], float] = time.monotonic
    epoch: Callable[[], float] = time.time


def scrub(text: str) -> str:
    raw = {os.environ.get(name, "") for name in (PROMOTE_TOKEN_ENV, "GH_TOKEN", "GITHUB_TOKEN")}
    secrets: set[str] = set()
    for value in raw:
        if len(value.strip()) >= MIN_SECRET_LENGTH:
            secrets.add(value)
            secrets.add(base64.b64encode(value.encode()).decode())
            secrets.add(base64.b64encode(f"x-access-token:{value}".encode()).decode())
    for secret in sorted(secrets, key=len, reverse=True):
        text = text.replace(secret, "***")
    return AUTHORIZATION_HEADER.sub("***", text)


class GhCli:
    def __init__(
        self,
        repo: str,
        *,
        clock: Clock | None = None,
        retries: int = GH_TRANSIENT_RETRIES,
        retry_delay: float = GH_RETRY_BASE_SEC,
    ) -> None:
        self.repo = repo
        self.clock = clock or Clock()
        self.retries = retries
        self.retry_delay = retry_delay

    def _gh(self, *args: str, retry: bool = False) -> str:
        attempt = 0
        while True:
            try:
                return subprocess.run(
                    ["gh", *args], check=True, capture_output=True, text=True, cwd=ROOT
                ).stdout
            except subprocess.CalledProcessError as exc:
                detail = scrub(exc.stderr or "").strip()
                if retry and attempt < self.retries and is_transient_gh_error(detail):
                    delay = self.retry_delay * (2**attempt)
                    print(
                        f"gh {' '.join(args[:2])} transient failure "
                        f"(attempt {attempt + 1}/{self.retries + 1}): {detail}; "
                        f"retrying in {delay:g}s"
                    )
                    self.clock.sleep(delay)
                    attempt += 1
                    continue
                print(f"gh {' '.join(args[:2])} failed: {detail}")
                raise

    def dispatch(self, workflow: str, ref: str, inputs: Mapping[str, str]) -> None:
        fields = [arg for key, value in inputs.items() for arg in ("-f", f"{key}={value}")]
        self._gh("workflow", "run", workflow, "--repo", self.repo, "--ref", ref, *fields)

    def runs(self, workflow: str, branch: str, head_sha: str) -> list[Run]:
        out = self._gh(
            "api",
            f"repos/{self.repo}/actions/workflows/{workflow}/runs",
            "-X",
            "GET",
            "-f",
            f"branch={branch}",
            "-f",
            f"head_sha={head_sha}",
            "-f",
            "event=workflow_dispatch",
            "-f",
            "per_page=100",
            retry=True,
        )
        return [
            Run(row["id"], row["status"], row["conclusion"])
            for row in sorted(json.loads(out)["workflow_runs"], key=lambda r: r["created_at"])
        ]

    def jobs(self, run_id: int) -> list[Job]:
        out = self._gh(
            "api",
            "--paginate",
            "--slurp",
            f"repos/{self.repo}/actions/runs/{run_id}/jobs?per_page=100",
            retry=True,
        )
        return [
            Job(job["name"], job["conclusion"]) for page in json.loads(out) for job in page["jobs"]
        ]

    def cancel(self, run_id: int) -> None:
        self._gh("api", "-X", "POST", f"repos/{self.repo}/actions/runs/{run_id}/cancel")


WORKFLOW_DIR = ".github/workflows"
PROMOTE_TOKEN_ENV = "PROMOTE_TOKEN"
AUTH_HEADER_KEY = "http.https://github.com/.extraheader"


def token_env(token: str) -> dict[str, str]:
    """Git config through the environment, so the token never appears in a command line or error."""
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    return {
        "GIT_CONFIG_COUNT": "2",
        "GIT_CONFIG_KEY_0": AUTH_HEADER_KEY,
        "GIT_CONFIG_VALUE_0": "",
        "GIT_CONFIG_KEY_1": AUTH_HEADER_KEY,
        "GIT_CONFIG_VALUE_1": f"AUTHORIZATION: basic {basic}",
    }


class Git:
    def __init__(self, cwd: Path = ROOT, remote: str = REMOTE) -> None:
        self.cwd = cwd
        self.remote = remote

    def _git(
        self, *args: str, check: bool = True, env: Mapping[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            check=check,
            capture_output=True,
            text=True,
            cwd=self.cwd,
            env={**os.environ, **env} if env else None,
        )

    def fetch(self) -> None:
        self._git("fetch", "--prune", self.remote)

    def rev_parse(self, branch: str) -> str:
        ref = f"refs/remotes/{self.remote}/{branch}^{{commit}}"
        return self._git("rev-parse", "--verify", ref).stdout.strip()

    def is_ancestor(self, ancestor: str, descendant: str) -> bool:
        return (
            self._git("merge-base", "--is-ancestor", ancestor, descendant, check=False).returncode
            == 0
        )

    def push(self, sha: str, branch: str, token: str | None = None) -> None:
        self._git(
            "push",
            self.remote,
            f"{sha}:refs/heads/{branch}",
            env=token_env(token) if token else None,
        )

    def touches_workflows(self, old: str, new: str) -> bool:
        out = self._git("diff", "--name-only", old, new, "--", WORKFLOW_DIR).stdout
        return bool(out.strip())

    def delete(self, branch: str) -> None:
        self._git("push", self.remote, "--delete", branch)

    def promote_branches(self) -> list[str]:
        out = self._git(
            "for-each-ref",
            "--format=%(refname:strip=3)",
            f"refs/remotes/{self.remote}/{BRANCH_PREFIX}",
        ).stdout
        return out.split()


def temp_branch(sha: str, epoch: int, run_id: str, attempt: str) -> str:
    return f"{BRANCH_PREFIX}{sha[:12]}-{epoch}-{run_id}-{attempt}"


TEMP_BRANCH_SHAPE = re.compile(r"[0-9a-f]{12}-(\d+)-\d+-\d+")


def created_at(name: str) -> int | None:
    match = TEMP_BRANCH_SHAPE.fullmatch(name.removeprefix(BRANCH_PREFIX))
    return int(match[1]) if match else None


def valid_target(target: str, release: str) -> bool:
    return target == release or target.startswith(CANARY_PREFIX)


def failures(
    runs: Mapping[str, Run | None], jobs: Mapping[int, Sequence[Job]], required: Sequence[str]
) -> list[str]:
    problems = []
    for workflow, run in runs.items():
        if run is None:
            problems.append(f"{workflow}: no run found")
        elif run.conclusion != "success":
            problems.append(f"{workflow}: run {run.id} {run.conclusion or run.status}")
    conclusions = {
        (workflow, job.name): job.conclusion
        for workflow, run in runs.items()
        if run is not None
        for job in jobs.get(run.id, ())
    }
    for name in required:
        found = [
            conclusion for (_, job_name), conclusion in conclusions.items() if job_name == name
        ]
        if not found:
            problems.append(f"required job {name}: missing")
        elif bad := [conclusion for conclusion in found if conclusion != "success"]:
            problems.append(f"required job {name}: {bad[0]}")
    return problems


def cancel_unfinished(gh: Gh, runs: Iterable[Run | None]) -> None:
    for run in runs:
        if run is not None and run.status != "completed":
            try:
                gh.cancel(run.id)
            except subprocess.CalledProcessError:
                print(f"could not cancel run {run.id}")


def wait_for_runs(
    gh: Gh,
    branch: str,
    sha: str,
    required: Sequence[str],
    *,
    timeout: float,
    interval: float,
    clock: Clock,
) -> list[str]:
    deadline = clock.now() + timeout
    consecutive_errors = 0
    while True:
        try:
            runs = {
                workflow: (found[-1] if (found := gh.runs(workflow, branch, sha)) else None)
                for workflow in CI_WORKFLOWS
            }
        except subprocess.CalledProcessError as exc:
            detail = scrub(exc.stderr or "").strip()
            consecutive_errors += 1
            if (
                consecutive_errors < MAX_POLL_ERRORS
                and clock.now() < deadline
                and is_transient_gh_error(detail)
            ):
                print(
                    f"transient poll failure ({consecutive_errors}/{MAX_POLL_ERRORS}): "
                    f"{detail}; retrying in {interval:g}s"
                )
                clock.sleep(interval)
                continue
            raise
        consecutive_errors = 0
        finished = [run for run in runs.values() if run is not None and run.status == "completed"]
        timed_out = len(finished) < len(runs) and clock.now() >= deadline
        if len(finished) == len(runs) or timed_out:
            jobs = {run.id: gh.jobs(run.id) for run in finished}
            problems = failures(runs, jobs, required)
            if timed_out:
                cancel_unfinished(gh, runs.values())
                problems.append("timed out")
            return problems
        clock.sleep(interval)


def push_reported(git: Git, sha: str, branch: str, token: str | None) -> bool:
    try:
        git.push(sha, branch, token)
    except subprocess.CalledProcessError as exc:
        detail = scrub(exc.stderr or "").strip()
        if detail:
            print(f"push of {branch} was rejected: {detail}")
        else:
            print(f"push of {branch} was rejected")
        return False
    return True


def refused_target(target: str, release: str) -> bool:
    if valid_target(target, release):
        return False
    print(f"refusing target {target}: use {release} or a {CANARY_PREFIX}* branch")
    return True


def push_token(git: Git, old: str, new: str) -> str | None:
    """`PROMOTE_TOKEN` when the range needs it, else None to keep the checkout's credential."""
    token = os.environ.get(PROMOTE_TOKEN_ENV) or None
    return token if token and git.touches_workflows(old, new) else None


def moved(git: Git, target: str, target_sha: str) -> bool:
    git.fetch()
    if git.rev_parse(target) == target_sha:
        return False
    print(f"{target} moved during the run; not promoting")
    return True


def validate(
    git: Git,
    gh: Gh,
    *,
    target: str,
    run_id: str,
    attempt: str,
    timeout: float,
    interval: float = 60,
    clock: Clock | None = None,
) -> tuple[int, Validated | None]:
    """Run the CI on the base tip. Returns the exit code and what `push` should promote."""
    clock = clock or Clock()
    cfg = branches.load()
    base = branches.base()
    if refused_target(target, cfg.release):
        return 1, None
    git.fetch()
    try:
        source_sha = git.rev_parse(base)
    except subprocess.CalledProcessError:
        print(f"{base} does not exist on origin: create it from {cfg.release} before promoting")
        return 1, None
    target_sha = git.rev_parse(target)
    print(f"{base} {source_sha[:12]} -> {target} {target_sha[:12]}")
    nightly = base == cfg.release and target == cfg.release
    if source_sha == target_sha and not nightly:
        print(f"{target} is already at {base}; dispatching only {STORYBOOK_WORKFLOW}")
        return 0, Validated(source_sha, target_sha)
    if not git.is_ancestor(target_sha, source_sha):
        print(f"{target} is not an ancestor of {base}: merge {target} into {base}")
        return 1, None
    branch = temp_branch(source_sha, int(clock.epoch()), run_id, attempt)
    if not push_reported(git, source_sha, branch, push_token(git, target_sha, source_sha)):
        return 1, None
    dispatched: list[str] = []
    for workflow in CI_WORKFLOWS:
        inputs = (
            {
                "compatibility-base": target_sha,
                "compatibility-base-ref": f"refs/heads/{target}",
            }
            if workflow == TEST_WORKFLOW
            else {}
        )
        try:
            gh.dispatch(workflow, branch, inputs)
            dispatched.append(workflow)
        except subprocess.CalledProcessError:
            cancel_unfinished(
                gh,
                (
                    found[-1] if (found := gh.runs(name, branch, source_sha)) else None
                    for name in dispatched
                ),
            )
            print(f"dispatching {workflow} on {branch} failed; leaving {branch} for cleanup")
            return 1, None
    problems = wait_for_runs(
        gh,
        branch,
        source_sha,
        cfg.required_jobs,
        timeout=timeout,
        interval=interval,
        clock=clock,
    )
    if problems:
        print("not promoting:\n  " + "\n  ".join(problems))
        return 1, None
    if moved(git, target, target_sha):
        return 1, None
    if nightly:
        print(f"{base} {source_sha[:12]} is green; nothing to promote")
        return 0, None
    return 0, Validated(source_sha, target_sha)


def push(git: Git, gh: Gh, validated: Validated, *, target: str, no_push: bool) -> int:
    """Fast-forward the target to the validated commit and dispatch the storybook deploy."""
    release = branches.release()
    sha, target_sha = validated.sha, validated.target_sha
    if refused_target(target, release) or moved(git, target, target_sha):
        return 1
    if sha != target_sha:
        if not git.is_ancestor(target_sha, sha):
            print(f"{target} is not an ancestor of {sha[:12]}; not promoting")
            return 1
        token = push_token(git, target_sha, sha)
        if no_push:
            how = f" with {PROMOTE_TOKEN_ENV}" if token else ""
            print(f"dry run: would push {sha}:refs/heads/{target}{how}")
        elif not push_reported(git, sha, target, token):
            return 1
        else:
            print(f"fast-forwarded {target} to {sha[:12]}")
    return dispatch_storybook(gh, target, no_push)


def dispatch_storybook(gh: Gh, target: str, no_push: bool) -> int:
    if no_push:
        print(f"dry run: would dispatch {STORYBOOK_WORKFLOW} on {target}")
        return 0
    try:
        gh.dispatch(STORYBOOK_WORKFLOW, target, {})
    except subprocess.CalledProcessError:
        print(f"{target} is promoted but dispatching {STORYBOOK_WORKFLOW} failed")
        return 1
    return 0


def cancel_branch_runs(git: Git, gh: Gh, branch: str) -> None:
    """Cancel the unfinished CI runs on ``branch``: a cancelled promote job leaves them running."""
    try:
        sha = git.rev_parse(branch)
        runs = [found[-1] if (found := gh.runs(w, branch, sha)) else None for w in CI_WORKFLOWS]
    except (subprocess.CalledProcessError, OSError, ValueError, KeyError) as exc:
        print(f"could not list the runs on {branch}: {type(exc).__name__}")
        return
    cancel_unfinished(gh, runs)


def cleanup(git: Git, *, run_id: str, attempt: str, now: float, gh: Gh | None = None) -> None:
    git.fetch()
    suffix = f"-{run_id}-{attempt}"
    for name in git.promote_branches():
        stamp = created_at(name)
        if stamp is None:
            continue
        own = name.endswith(suffix)
        if own and gh is not None:
            cancel_branch_runs(git, gh, name)
        if own or now - stamp > STALE_SECONDS:
            git.delete(name)


def parse_args(argv: Sequence[str]) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    commands = {name: sub.add_parser(name) for name in ("validate", "push", "cleanup")}
    for name in ("validate", "cleanup"):
        commands[name].add_argument("--run-id", default=os.environ.get("GITHUB_RUN_ID", "0"))
        commands[name].add_argument("--attempt", default=os.environ.get("GITHUB_RUN_ATTEMPT", "1"))
    for name in ("validate", "push"):
        commands[name].add_argument("--target", default=branches.release())
    commands["validate"].add_argument("--timeout-minutes", type=float, default=320)
    commands["push"].add_argument("--sha", required=True)
    commands["push"].add_argument("--target-sha", required=True)
    commands["push"].add_argument("--no-push", action="store_true")
    return parser.parse_args(argv)


def hand_over(validated: Validated) -> None:
    lines = f"sha={validated.sha}\ntarget-sha={validated.target_sha}\n"
    print(lines, end="")
    if path := os.environ.get("GITHUB_OUTPUT"):
        with open(path, "a", encoding="utf-8") as output:
            output.write(lines)


def main(argv: Sequence[str] | None = None, *, git: Git | None = None, gh: Gh | None = None) -> int:
    args = parse_args(sys.argv[1:] if argv is None else argv)
    git = git or Git()
    if args.command != "cleanup":
        ref = os.environ.get("GITHUB_REF")
        if ref and ref != f"refs/heads/{branches.release()}":
            print(f"refusing to promote from {ref}: run from {branches.release()}")
            return 1
    if args.command == "cleanup":
        repo = os.environ.get("GITHUB_REPOSITORY")
        gh = gh or (GhCli(repo) if repo else None)
        cleanup(git, run_id=args.run_id, attempt=args.attempt, now=time.time(), gh=gh)
        return 0
    gh = gh or GhCli(os.environ["GITHUB_REPOSITORY"])
    if args.command == "push":
        validated = Validated(args.sha, args.target_sha)
        return push(git, gh, validated, target=args.target, no_push=args.no_push)
    code, result = validate(
        git,
        gh,
        target=args.target,
        run_id=args.run_id,
        attempt=args.attempt,
        timeout=args.timeout_minutes * 60,
    )
    if result is not None:
        hand_over(result)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
