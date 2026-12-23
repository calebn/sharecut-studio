"""scripts/promote.py against a temporary bare origin and a scripted GitHub."""

from __future__ import annotations

import base64
import json
import os
import subprocess
from collections.abc import Callable, Mapping
from dataclasses import dataclass, field
from pathlib import Path

import pytest

from script_loader import load_script

promote = load_script("promote", register=True)

REQUIRED = ["pytest", "frontend", "frontend-e2e", "gitleaks-history"]
GREEN = ("completed", "success")


def sh(cwd: Path, *args: str) -> str:
    return subprocess.run(
        ["git", *args], cwd=cwd, check=True, capture_output=True, text=True
    ).stdout.strip()


def commit(cwd: Path, name: str) -> str:
    (cwd / name).write_text(name)
    sh(cwd, "add", name)
    sh(cwd, "commit", "-q", "-m", name)
    return sh(cwd, "rev-parse", "HEAD")


@dataclass
class Repo:
    origin: Path
    clone: Path
    other: Path

    def remote_sha(self, branch: str) -> str | None:
        out = sh(self.origin, "for-each-ref", "--format=%(objectname)", f"refs/heads/{branch}")
        return out or None

    def remote_branches(self) -> list[str]:
        return sh(self.origin, "for-each-ref", "--format=%(refname:short)", "refs/heads").split()

    def advance(self, branch: str) -> str:
        sh(self.other, "fetch", "-q", "origin")
        sh(self.other, "checkout", "-q", "-B", branch, f"origin/{branch}")
        sha = commit(
            self.other, f"{branch}-{len(self.remote_branches())}-{self.remote_sha(branch)}"
        )
        sh(self.other, "push", "-q", "origin", f"{branch}:{branch}")
        return sha


@pytest.fixture
def repo(tmp_path: Path, monkeypatch) -> Repo:
    monkeypatch.setenv("SHARECUT_BASE_BRANCH", "develop")
    monkeypatch.delenv("GITHUB_REF", raising=False)
    monkeypatch.delenv("GITHUB_REPOSITORY", raising=False)
    origin = tmp_path / "origin.git"
    sh(tmp_path, "init", "-q", "--bare", "-b", "main", str(origin))
    seed = tmp_path / "seed"
    sh(tmp_path, "init", "-q", "-b", "main", str(seed))
    sh(seed, "config", "user.email", "t@example.com")
    sh(seed, "config", "user.name", "t")
    commit(seed, "one")
    sh(seed, "remote", "add", "origin", str(origin))
    sh(seed, "push", "-q", "origin", "main")
    sh(seed, "checkout", "-q", "-b", "develop")
    commit(seed, "two")
    sh(seed, "push", "-q", "origin", "develop")
    clone = tmp_path / "clone"
    sh(tmp_path, "clone", "-q", str(origin), str(clone))
    sh(clone, "config", "user.email", "t@example.com")
    sh(clone, "config", "user.name", "t")
    other = tmp_path / "other"
    sh(tmp_path, "clone", "-q", str(origin), str(other))
    sh(other, "config", "user.email", "t@example.com")
    sh(other, "config", "user.name", "t")
    assert sh(clone, "remote", "get-url", "origin") == str(origin)
    assert Path(sh(clone, "remote", "get-url", "origin")).is_relative_to(tmp_path)
    return Repo(origin, clone, other)


@dataclass
class FakeGh:
    outcomes: Mapping[str, tuple[str, str | None]] = field(default_factory=dict)
    jobs_by_workflow: Mapping[str, Mapping[str, str | None]] = field(default_factory=dict)
    missing: frozenset[str] = frozenset()
    fail_dispatch: frozenset[str] = frozenset()
    fail_ci_dispatch: frozenset[str] = frozenset()
    on_poll: Callable[[], None] | None = None
    dispatched: list[tuple[str, str, dict[str, str]]] = field(default_factory=list)
    polls: list[tuple[str, str, str]] = field(default_factory=list)
    cancelled: list[int] = field(default_factory=list)

    def dispatch(self, workflow: str, ref: str, inputs: Mapping[str, str]) -> None:
        failing = self.fail_ci_dispatch if ref.startswith("promote/") else self.fail_dispatch
        if workflow in failing:
            raise subprocess.CalledProcessError(1, "gh", stderr="boom")
        self.dispatched.append((workflow, ref, dict(inputs)))

    def run_id(self, workflow: str) -> int:
        return 1000 + promote.CI_WORKFLOWS.index(workflow)

    def runs(self, workflow: str, branch: str, head_sha: str) -> list:
        self.polls.append((workflow, branch, head_sha))
        if self.on_poll:
            self.on_poll()
        dispatched = any(w == workflow and ref == branch for w, ref, _ in self.dispatched)
        if workflow in self.missing or not dispatched:
            return []
        status, conclusion = self.outcomes.get(workflow, GREEN)
        return [promote.Run(self.run_id(workflow), status, conclusion)]

    def jobs(self, run_id: int) -> list:
        workflow = promote.CI_WORKFLOWS[run_id - 1000]
        default = {
            "test.yml": {"pytest": "success", "frontend": "success", "frontend-e2e": "success"},
            "secret-scan.yml": {"gitleaks-history": "success"},
        }.get(workflow, {})
        jobs = self.jobs_by_workflow.get(workflow, default)
        return [promote.Job(name, conclusion) for name, conclusion in jobs.items()]

    def cancel(self, run_id: int) -> None:
        self.cancelled.append(run_id)

    def deploys(self) -> list[tuple[str, str, dict]]:
        return [
            d
            for d in self.dispatched
            if d[0] == "storybook.yml" and not d[1].startswith("promote/")
        ]

    def ci_dispatches(self) -> list[str]:
        return [
            w
            for w, ref, _ in self.dispatched
            if w in promote.CI_WORKFLOWS and ref.startswith("promote/")
        ]


@dataclass
class FakeClock:
    t: float = 0.0
    slept: float = 0.0
    sleeps: list[float] = field(default_factory=list)

    def now(self) -> float:
        return self.t

    def sleep(self, seconds: float) -> None:
        self.t += seconds
        self.slept += seconds
        self.sleeps.append(seconds)


EPOCH = 1_700_000_000


def go(repo: Repo, gh: FakeGh, *, no_push: bool = False, target: str = "main", timeout=600) -> int:
    return run_steps(promote.Git(repo.clone), gh, no_push=no_push, target=target, timeout=timeout)


def validate(git, gh: FakeGh, *, target: str = "main", timeout=600, run_id="77", attempt="2"):
    clock = FakeClock()
    return promote.validate(
        git,
        gh,
        target=target,
        run_id=run_id,
        attempt=attempt,
        timeout=timeout,
        interval=60,
        clock=promote.Clock(sleep=clock.sleep, now=clock.now, epoch=lambda: EPOCH),
    )


def run_steps(git, gh: FakeGh, *, no_push: bool = False, target: str = "main", **kwargs) -> int:
    """The workflow's two steps: validate, then push when validate asked for it."""
    code, validated = validate(git, gh, target=target, **kwargs)
    if validated is None:
        return code
    return promote.push(git, gh, validated, target=target, no_push=no_push)


def test_green_run_fast_forwards_main_and_dispatches_storybook(repo: Repo) -> None:
    develop = repo.remote_sha("develop")
    main_before = repo.remote_sha("main")
    gh = FakeGh()

    assert go(repo, gh) == 0

    assert repo.remote_sha("main") == develop
    branch = f"promote/{develop[:12]}-{EPOCH}-77-2"
    assert gh.ci_dispatches() == list(promote.CI_WORKFLOWS)
    assert {
        ref
        for w, ref, _ in gh.dispatched
        if w in promote.CI_WORKFLOWS and ref.startswith("promote/")
    } == {branch}
    assert dict((w, i) for w, _, i in gh.dispatched)["test.yml"] == {
        "compatibility-base": main_before,
        "compatibility-base-ref": "refs/heads/main",
    }
    assert gh.dispatched[-1] == ("storybook.yml", "main", {})
    assert {(w, b, s) for w, b, s in gh.polls} == {
        (w, branch, develop) for w in promote.CI_WORKFLOWS
    }


def test_no_push_runs_everything_but_leaves_main_alone(repo: Repo, capsys) -> None:
    main_before = repo.remote_sha("main")
    gh = FakeGh()

    assert go(repo, gh, no_push=True) == 0

    assert repo.remote_sha("main") == main_before
    assert gh.ci_dispatches() == list(promote.CI_WORKFLOWS)
    assert gh.deploys() == []
    out = capsys.readouterr().out
    assert f"dry run: would push {repo.remote_sha('develop')}:refs/heads/main" in out
    assert "dry run: would dispatch storybook.yml on main" in out


@pytest.mark.parametrize(
    "outcomes",
    [
        {"desktop.yml": ("completed", "failure")},
        {"test.yml": ("completed", "cancelled")},
        {"secret-scan.yml": ("completed", "skipped")},
        {"registry-backup-windows.yml": ("in_progress", None)},
    ],
)
def test_a_run_that_is_not_green_blocks_the_push(repo: Repo, outcomes) -> None:
    main_before = repo.remote_sha("main")

    assert go(repo, FakeGh(outcomes=outcomes)) == 1

    assert repo.remote_sha("main") == main_before


def test_a_missing_run_blocks_the_push(repo: Repo) -> None:
    main_before = repo.remote_sha("main")
    gh = FakeGh(missing=frozenset({"desktop.yml"}))

    assert go(repo, gh, timeout=180) == 1

    assert repo.remote_sha("main") == main_before


def test_timeout_blocks_the_push_after_polling_until_the_deadline(repo: Repo, capsys) -> None:
    gh = FakeGh(outcomes={"test.yml": ("in_progress", None)})
    main_before = repo.remote_sha("main")

    assert go(repo, gh, timeout=300) == 1

    assert repo.remote_sha("main") == main_before
    assert "timed out" in capsys.readouterr().out
    assert len([p for p in gh.polls if p[0] == "test.yml"]) == 6
    assert gh.cancelled == [gh.run_id("test.yml")]


def test_a_finished_red_run_cancels_nothing(repo: Repo) -> None:
    gh = FakeGh(outcomes={"desktop.yml": ("completed", "failure")})

    assert go(repo, gh) == 1

    assert gh.cancelled == []


def test_job_conclusions_are_keyed_by_workflow_and_name() -> None:
    runs = {
        "test.yml": promote.Run(1, "completed", "success"),
        "secret-scan.yml": promote.Run(2, "completed", "success"),
    }
    jobs = {
        1: [promote.Job("pytest", "success")],
        2: [promote.Job("pytest", "failure"), promote.Job("gitleaks-history", "success")],
    }

    assert promote.failures(runs, jobs, ["pytest", "gitleaks-history"]) == [
        "required job pytest: failure"
    ]


def test_run_refuses_to_start_from_a_ref_other_than_the_release_branch(
    repo: Repo, monkeypatch
) -> None:
    gh = FakeGh()
    monkeypatch.setenv("GITHUB_REF", "refs/heads/feature/x")

    git = promote.Git(repo.clone)
    push = ["push", "--sha", repo.remote_sha("develop"), "--target-sha", repo.remote_sha("main")]

    assert promote.main(["validate"], git=git, gh=gh) == 1
    assert promote.main(push, git=git, gh=gh) == 1
    assert repo.remote_sha("main") != repo.remote_sha("develop")

    assert gh.dispatched == []


def test_run_starts_from_the_release_branch_ref(repo: Repo, monkeypatch) -> None:
    monkeypatch.setenv("GITHUB_REF", "refs/heads/main")
    monkeypatch.setattr(promote.time, "sleep", lambda _: None)

    assert promote.main(["validate"], git=promote.Git(repo.clone), gh=FakeGh()) == 0


def write_fake_gh(directory: Path, responses: Mapping[str, str]) -> Path:
    script = directory / "gh"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        "with open(os.environ['GH_LOG'], 'a') as log:\n"
        "    log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        f"responses = {dict(responses)!r}\n"
        "key = next((k for k in responses if k in ' '.join(sys.argv[1:])), None)\n"
        "sys.stdout.write(responses.get(key, ''))\n"
    )
    script.chmod(0o755)
    return script


def test_gh_cli_builds_the_expected_calls_and_parses_responses(tmp_path: Path, monkeypatch) -> None:
    runs_body = json.dumps(
        {
            "workflow_runs": [
                {"id": 2, "status": "completed", "conclusion": "success", "created_at": "2"},
                {"id": 1, "status": "in_progress", "conclusion": None, "created_at": "1"},
            ]
        }
    )
    jobs_body = json.dumps(
        [
            {"jobs": [{"name": "pytest", "conclusion": "success"}]},
            {"jobs": [{"name": "frontend", "conclusion": None}]},
        ]
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    write_fake_gh(bin_dir, {"/workflows/": runs_body, "/jobs": jobs_body})
    log = tmp_path / "gh.log"
    monkeypatch.setenv("PATH", f"{bin_dir}:{os.environ['PATH']}")
    monkeypatch.setenv("GH_LOG", str(log))
    gh = promote.GhCli("o/r")

    gh.dispatch("test.yml", "promote/x", {"a": "1", "b": "2"})
    found = gh.runs("test.yml", "promote/x", "abc")
    jobs = gh.jobs(7)
    gh.cancel(7)

    assert found == [promote.Run(1, "in_progress", None), promote.Run(2, "completed", "success")]
    assert jobs == [promote.Job("pytest", "success"), promote.Job("frontend", None)]
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert calls[0] == [
        "workflow",
        "run",
        "test.yml",
        "--repo",
        "o/r",
        "--ref",
        "promote/x",
        "-f",
        "a=1",
        "-f",
        "b=2",
    ]
    assert calls[1][:3] == ["api", "repos/o/r/actions/workflows/test.yml/runs", "-X"]
    assert {"branch=promote/x", "head_sha=abc", "event=workflow_dispatch"} <= set(calls[1])
    assert calls[2] == [
        "api",
        "--paginate",
        "--slurp",
        "repos/o/r/actions/runs/7/jobs?per_page=100",
    ]
    assert calls[3] == ["api", "-X", "POST", "repos/o/r/actions/runs/7/cancel"]


@pytest.mark.parametrize(
    ("jobs", "problem"),
    [
        (
            {"pytest": "skipped", "frontend": "success", "frontend-e2e": "success"},
            "pytest: skipped",
        ),
        ({"pytest": "success", "frontend": "success"}, "frontend-e2e: missing"),
        (
            {"pytest": "success", "frontend": "failure", "frontend-e2e": "success"},
            "frontend: failure",
        ),
    ],
)
def test_every_required_job_must_succeed_even_when_the_runs_do(
    repo: Repo, jobs, problem: str, capsys
) -> None:
    main_before = repo.remote_sha("main")

    assert go(repo, FakeGh(jobs_by_workflow={"test.yml": jobs})) == 1

    assert repo.remote_sha("main") == main_before
    assert f"required job {problem}" in capsys.readouterr().out


def test_diverged_main_fails_before_anything_is_pushed_or_dispatched(repo: Repo, capsys) -> None:
    repo.advance("main")
    branches_before = repo.remote_branches()
    gh = FakeGh()

    assert go(repo, gh) == 1

    assert gh.dispatched == []
    assert repo.remote_branches() == branches_before
    assert "merge main into develop" in capsys.readouterr().out


def test_a_missing_base_branch_fails_with_a_clear_message(repo: Repo, capsys) -> None:
    sh(repo.origin, "branch", "-D", "develop")
    gh = FakeGh()

    assert go(repo, gh) == 1

    assert gh.dispatched == []
    assert "develop does not exist on origin" in capsys.readouterr().out


def test_main_moving_during_the_run_blocks_the_push(repo: Repo, capsys) -> None:
    moved: list[str] = []

    def move_main() -> None:
        if not moved:
            moved.append(repo.advance("main"))

    gh = FakeGh(on_poll=move_main)

    assert go(repo, gh) == 1

    assert repo.remote_sha("main") == moved[0]
    assert "moved during the run" in capsys.readouterr().out


def test_when_main_equals_develop_only_storybook_is_dispatched(repo: Repo) -> None:
    sh(repo.other, "push", "-q", "origin", f"{repo.remote_sha('develop')}:refs/heads/main")
    gh = FakeGh()

    assert go(repo, gh) == 0

    assert gh.deploys() == [("storybook.yml", "main", {})]
    assert repo.remote_branches() == ["develop", "main"]


def test_a_failed_storybook_dispatch_fails_the_run_without_rolling_back(repo: Repo) -> None:
    develop = repo.remote_sha("develop")

    assert go(repo, FakeGh(fail_dispatch=frozenset({"storybook.yml"}))) == 1

    assert repo.remote_sha("main") == develop


def test_target_other_than_main_is_promoted_there(repo: Repo) -> None:
    sh(repo.other, "push", "-q", "origin", f"{repo.remote_sha('main')}:refs/heads/promote-canary")
    gh = FakeGh()

    assert go(repo, gh, target="promote-canary") == 0

    assert repo.remote_sha("promote-canary") == repo.remote_sha("develop")
    assert gh.dispatched[-1] == ("storybook.yml", "promote-canary", {})


def test_base_equal_to_release_runs_the_full_ci_and_pushes_nothing(
    repo: Repo, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("SHARECUT_BASE_BRANCH", "main")
    gh = FakeGh()
    main = repo.remote_sha("main")
    branches_before = repo.remote_branches()

    assert go(repo, gh) == 0

    branch = f"promote/{main[:12]}-{EPOCH}-77-2"
    assert gh.ci_dispatches() == list(promote.CI_WORKFLOWS)
    assert {
        ref
        for w, ref, _ in gh.dispatched
        if w in promote.CI_WORKFLOWS and ref.startswith("promote/")
    } == {branch}
    assert gh.deploys() == []
    assert dict((w, i) for w, _, i in gh.dispatched)["test.yml"] == {
        "compatibility-base": main,
        "compatibility-base-ref": "refs/heads/main",
    }
    assert repo.remote_sha("main") == main
    assert sorted(repo.remote_branches()) == sorted([*branches_before, branch])
    assert "nothing to promote" in capsys.readouterr().out


@pytest.mark.parametrize(
    ("outcomes", "jobs"),
    [
        ({"desktop.yml": ("completed", "failure")}, None),
        ({"storybook.yml": ("completed", "failure")}, None),
        ({"test.yml": ("completed", "skipped")}, None),
        ({}, {"test.yml": {"pytest": "failure", "frontend": "success", "frontend-e2e": "success"}}),
    ],
)
def test_a_red_nightly_on_the_release_branch_exits_non_zero(
    repo: Repo, monkeypatch, outcomes, jobs
) -> None:
    monkeypatch.setenv("SHARECUT_BASE_BRANCH", "main")
    gh = FakeGh(outcomes=outcomes, jobs_by_workflow=jobs or {})
    main = repo.remote_sha("main")

    assert go(repo, gh) == 1

    assert repo.remote_sha("main") == main
    assert gh.deploys() == []


def test_a_canary_target_still_pushes_while_base_equals_release(repo: Repo, monkeypatch) -> None:
    monkeypatch.setenv("SHARECUT_BASE_BRANCH", "main")
    sh(repo.other, "push", "-q", "origin", f"{repo.remote_sha('main')}:refs/heads/promote-canary")
    main = repo.advance("main")
    gh = FakeGh()

    assert go(repo, gh, target="promote-canary") == 0

    assert repo.remote_sha("promote-canary") == main
    assert gh.dispatched[-1] == ("storybook.yml", "promote-canary", {})


def test_unlisted_targets_are_refused_before_anything_is_pushed(repo: Repo, capsys) -> None:
    gh = FakeGh()
    branches_before = repo.remote_branches()

    assert go(repo, gh, target="develop") == 1
    assert go(repo, gh, target="release/x") == 1

    assert "refusing target" in capsys.readouterr().out
    assert gh.dispatched == []
    assert repo.remote_branches() == branches_before


def test_no_git_command_forces_a_push(repo: Repo, monkeypatch) -> None:
    calls: list[list[str]] = []
    real = subprocess.run

    def spy(cmd, *args, **kwargs):
        calls.append(list(cmd))
        return real(cmd, *args, **kwargs)

    monkeypatch.setattr(promote.subprocess, "run", spy)

    assert go(repo, FakeGh()) == 0
    promote.cleanup(promote.Git(repo.clone), run_id="77", attempt="2", now=0)

    pushes = [c for c in calls if c[:2] == ["git", "push"]]
    assert len(pushes) >= 3
    for argv in pushes:
        assert not [
            a
            for a in argv
            if a in ("-f", "--force") or a.startswith("--force-with") or a.startswith("+")
        ]


def test_cleanup_deletes_this_runs_branch_and_sweeps_by_creation_epoch(repo: Repo) -> None:
    develop = repo.remote_sha("develop")
    names = (
        f"promote/{'a' * 12}-{EPOCH}-5-1",
        f"promote/{'b' * 12}-{EPOCH + 7200}-77-2",
        f"promote/{'c' * 12}-{EPOCH + 7200}-77-1",
    )
    for name in names:
        sh(repo.other, "push", "-q", "origin", f"{develop}:refs/heads/{name}")

    promote.cleanup(promote.Git(repo.clone), run_id="77", attempt="2", now=EPOCH + 3600)
    assert sorted(repo.remote_branches()) == ["develop", "main", names[0], names[2]]

    promote.cleanup(promote.Git(repo.clone), run_id="78", attempt="1", now=EPOCH + 86400 + 3600)
    assert sorted(repo.remote_branches()) == ["develop", "main", names[2]]

    promote.cleanup(promote.Git(repo.clone), run_id="78", attempt="1", now=EPOCH + 3 * 86400)
    assert sorted(repo.remote_branches()) == ["develop", "main"]


def test_cleanup_keeps_promote_branches_outside_the_generated_name_shape(repo: Repo) -> None:
    develop = repo.remote_sha("develop")
    names = ("promote/hand-made", "promote/aaa-1-5-1", f"promote/{'a' * 12}-1-5")
    for name in names:
        sh(repo.other, "push", "-q", "origin", f"{develop}:refs/heads/{name}")

    promote.cleanup(promote.Git(repo.clone), run_id="5", attempt="1", now=10 * 86400)

    assert set(names) <= set(repo.remote_branches())


def test_cleanup_ignores_the_commit_date_of_the_branch_tip(repo: Repo) -> None:
    develop = repo.remote_sha("develop")
    commit_time = int(sh(repo.clone, "log", "-1", "--format=%ct", develop))
    name = f"promote/{'a' * 12}-{commit_time + 2 * 86400}-5-1"
    sh(repo.other, "push", "-q", "origin", f"{develop}:refs/heads/{name}")

    promote.cleanup(promote.Git(repo.clone), run_id="9", attempt="1", now=commit_time + 2 * 86400)

    assert name in repo.remote_branches()


def test_cli_cleanup_uses_the_env_run_identity(repo: Repo, monkeypatch) -> None:
    develop = repo.remote_sha("develop")
    sh(repo.other, "push", "-q", "origin", f"{develop}:refs/heads/promote/abcabcabcabc-1-9-3")
    monkeypatch.setenv("GITHUB_RUN_ID", "9")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "3")

    assert promote.main(["cleanup"], git=promote.Git(repo.clone)) == 0

    assert "promote/abcabcabcabc-1-9-3" not in repo.remote_branches()


def test_cleanup_cancels_only_this_runs_unfinished_runs_before_deleting(repo: Repo) -> None:
    develop = repo.remote_sha("develop")
    own = f"promote/{'a' * 12}-{EPOCH}-77-2"
    stale = f"promote/{'b' * 12}-{EPOCH}-5-1"
    for name in (own, stale):
        sh(repo.other, "push", "-q", "origin", f"{develop}:refs/heads/{name}")
    gh = FakeGh(outcomes={"test.yml": ("in_progress", None), "desktop.yml": ("in_progress", None)})
    gh.dispatched += [
        ("test.yml", own, {}),
        ("secret-scan.yml", own, {}),
        ("desktop.yml", stale, {}),
    ]

    promote.cleanup(promote.Git(repo.clone), run_id="77", attempt="2", now=EPOCH + 2 * 86400, gh=gh)

    assert gh.cancelled == [gh.run_id("test.yml")]
    assert {(w, b, s) for w, b, s in gh.polls} == {(w, own, develop) for w in promote.CI_WORKFLOWS}
    assert sorted(repo.remote_branches()) == ["develop", "main"]


def test_cleanup_deletes_this_runs_branch_when_its_runs_cannot_be_listed(repo: Repo) -> None:
    develop = repo.remote_sha("develop")
    own = f"promote/{'a' * 12}-{EPOCH}-77-2"
    sh(repo.other, "push", "-q", "origin", f"{develop}:refs/heads/{own}")

    class Unlistable(FakeGh):
        def runs(self, workflow: str, branch: str, head_sha: str) -> list:
            raise subprocess.CalledProcessError(1, "gh", stderr="boom")

    gh = Unlistable()
    promote.cleanup(promote.Git(repo.clone), run_id="77", attempt="2", now=EPOCH, gh=gh)

    assert gh.cancelled == []
    assert own not in repo.remote_branches()


def test_cli_cleanup_cancels_with_the_given_gh(repo: Repo, monkeypatch) -> None:
    develop = repo.remote_sha("develop")
    own = "promote/abcabcabcabc-1-9-3"
    sh(repo.other, "push", "-q", "origin", f"{develop}:refs/heads/{own}")
    monkeypatch.setenv("GITHUB_RUN_ID", "9")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "3")
    gh = FakeGh(outcomes={"test.yml": ("queued", None)})
    gh.dispatched.append(("test.yml", own, {}))

    assert promote.main(["cleanup"], git=promote.Git(repo.clone), gh=gh) == 0

    assert gh.cancelled == [gh.run_id("test.yml")]
    assert own not in repo.remote_branches()


@pytest.mark.parametrize(
    "error",
    [FileNotFoundError("gh"), json.JSONDecodeError("bad", "", 0), KeyError("workflow_runs")],
    ids=["no-gh", "bad-json", "missing-key"],
)
def test_cleanup_deletes_branches_when_listing_runs_breaks(repo: Repo, error: Exception) -> None:
    develop = repo.remote_sha("develop")
    own = f"promote/{'a' * 12}-{EPOCH}-77-2"
    sh(repo.other, "push", "-q", "origin", f"{develop}:refs/heads/{own}")

    class Broken(FakeGh):
        def runs(self, workflow: str, branch: str, head_sha: str) -> list:
            raise error

    promote.cleanup(promote.Git(repo.clone), run_id="77", attempt="2", now=EPOCH, gh=Broken())

    assert own not in repo.remote_branches()


def test_cli_cleanup_builds_gh_from_the_repository_env(repo: Repo, monkeypatch) -> None:
    develop = repo.remote_sha("develop")
    own = "promote/abcabcabcabc-1-9-3"
    sh(repo.other, "push", "-q", "origin", f"{develop}:refs/heads/{own}")
    monkeypatch.setenv("GITHUB_RUN_ID", "9")
    monkeypatch.setenv("GITHUB_RUN_ATTEMPT", "3")
    monkeypatch.setenv("GITHUB_REPOSITORY", "owner/name")
    gh = FakeGh(outcomes={"test.yml": ("in_progress", None)})
    gh.dispatched.append(("test.yml", own, {}))
    built: list[str] = []

    def fake_cli(repo_name: str) -> FakeGh:
        built.append(repo_name)
        return gh

    monkeypatch.setattr(promote, "GhCli", fake_cli)

    assert promote.main(["cleanup"], git=promote.Git(repo.clone)) == 0

    assert built == ["owner/name"]
    assert gh.cancelled == [gh.run_id("test.yml")]


def test_cli_validate_hands_the_validated_commits_to_cli_push(
    repo: Repo, monkeypatch, tmp_path: Path
) -> None:
    gh = FakeGh()
    monkeypatch.setattr(promote.time, "sleep", lambda _: None)
    develop, main_before = repo.remote_sha("develop"), repo.remote_sha("main")
    output = tmp_path / "github_output"
    monkeypatch.setenv("GITHUB_OUTPUT", str(output))

    assert (
        promote.main(
            ["validate", "--target", "main", "--run-id", "5", "--attempt", "1"],
            git=promote.Git(repo.clone),
            gh=gh,
        )
        == 0
    )

    assert repo.remote_sha("main") == main_before
    assert gh.deploys() == []
    assert any(ref.endswith("-5-1") for _, ref, _ in gh.dispatched)
    assert output.read_text() == f"sha={develop}\ntarget-sha={main_before}\n"

    push = ["push", "--target", "main", "--sha", develop, "--target-sha", main_before]
    assert promote.main([*push, "--no-push"], git=promote.Git(repo.clone), gh=gh) == 0
    assert repo.remote_sha("main") == main_before
    assert promote.main(push, git=promote.Git(repo.clone), gh=gh) == 0
    assert repo.remote_sha("main") == develop
    assert gh.deploys() == [("storybook.yml", "main", {})]


class ExpiringTokenGit(promote.Git):
    """Rejects a token the way GitHub rejects an installation token past its hour."""

    def __init__(self, cwd: Path, expired: set[str]) -> None:
        super().__init__(cwd)
        self.expired = expired
        self.tokens: list[tuple[str, str | None]] = []

    def push(self, sha: str, branch: str, token: str | None = None) -> None:
        if token in self.expired:
            raise subprocess.CalledProcessError(128, "git", stderr="could not read Username")
        self.tokens.append((branch, token))
        super().push(sha, branch, token)


def test_the_target_push_uses_the_token_minted_after_ci(repo: Repo, monkeypatch) -> None:
    add_workflow_change(repo)
    first, second = fake_secret("first", "-installation"), fake_secret("second", "-installation")
    git = ExpiringTokenGit(repo.clone, expired=set())
    monkeypatch.setenv("PROMOTE_TOKEN", first)

    code, validated = validate(git, FakeGh(on_poll=lambda: git.expired.add(first)))
    assert code == 0
    monkeypatch.setenv("PROMOTE_TOKEN", second)

    assert promote.push(git, FakeGh(), validated, target="main", no_push=False) == 0
    assert [token for _, token in git.tokens] == [first, second]
    assert repo.remote_sha("main") == repo.remote_sha("develop")


def test_push_refuses_a_target_that_moved_after_validation(repo: Repo, capsys) -> None:
    gh = FakeGh()
    _, validated = validate(promote.Git(repo.clone), gh)
    moved = repo.advance("main")

    assert promote.push(promote.Git(repo.clone), gh, validated, target="main", no_push=False) == 1
    assert repo.remote_sha("main") == moved
    assert gh.deploys() == []
    assert "main moved during the run" in capsys.readouterr().out


def test_push_sends_the_validated_commit_even_when_develop_moved_on(repo: Repo) -> None:
    gh = FakeGh()
    _, validated = validate(promote.Git(repo.clone), gh)
    develop = repo.remote_sha("develop")
    repo.advance("develop")

    assert promote.push(promote.Git(repo.clone), gh, validated, target="main", no_push=False) == 0
    assert repo.remote_sha("main") == develop


def test_push_refuses_a_commit_that_does_not_descend_from_the_target(repo: Repo) -> None:
    gh = FakeGh()
    moved = repo.advance("main")
    diverged = promote.Validated(sha=repo.remote_sha("develop"), target_sha=moved)

    assert promote.push(promote.Git(repo.clone), gh, diverged, target="main", no_push=False) == 1
    assert repo.remote_sha("main") == moved
    assert gh.deploys() == []


def test_push_refuses_an_unlisted_target(repo: Repo) -> None:
    develop = repo.remote_sha("develop")
    validated = promote.Validated(sha=develop, target_sha=develop)

    assert (
        promote.push(promote.Git(repo.clone), FakeGh(), validated, target="x", no_push=False) == 1
    )


def test_base_env_override_selects_the_frozen_source(repo: Repo, monkeypatch) -> None:
    sh(repo.other, "push", "-q", "origin", f"{repo.remote_sha('develop')}:refs/heads/trunk")
    monkeypatch.setenv("SHARECUT_BASE_BRANCH", "trunk")
    commit_sha = repo.advance("trunk")
    gh = FakeGh()

    assert go(repo, gh) == 0

    assert repo.remote_sha("main") == commit_sha


class SpyGit(promote.Git):
    def __init__(self, cwd: Path) -> None:
        super().__init__(cwd)
        self.pushes: list[tuple[str, Mapping[str, str] | None]] = []

    def _git(self, *args, check=True, env=None):
        if args[0] == "push" and "--delete" not in args:
            self.pushes.append((args[2].split(":refs/heads/")[1], env))
        return super()._git(*args, check=check, env=env)


def run_with_spy(repo: Repo) -> SpyGit:
    spy = SpyGit(repo.clone)
    assert run_steps(spy, FakeGh()) == 0
    return spy


def test_promote_token_is_not_used_when_the_range_has_no_workflow_change(
    repo: Repo, monkeypatch
) -> None:
    monkeypatch.setenv("PROMOTE_TOKEN", "pat-secret")

    spy = run_with_spy(repo)

    assert [env for _, env in spy.pushes] == [None, None]


def test_promote_token_pushes_both_the_temp_branch_and_the_final_fast_forward_when_workflows_change(
    repo: Repo, monkeypatch
) -> None:
    monkeypatch.setenv("PROMOTE_TOKEN", "pat-secret")
    sh(repo.other, "fetch", "-q", "origin")
    sh(repo.other, "checkout", "-q", "-B", "develop", "origin/develop")
    workflow = repo.other / ".github" / "workflows" / "x.yml"
    workflow.parent.mkdir(parents=True)
    commit(repo.other, ".github/workflows/x.yml")
    sh(repo.other, "push", "-q", "origin", "develop")

    spy = run_with_spy(repo)

    expected = promote.token_env("pat-secret")
    assert [(branch.split("-")[0].split("/")[0], env) for branch, env in spy.pushes] == [
        ("promote", expected),
        ("main", expected),
    ]
    assert repo.remote_sha("main") == repo.remote_sha("develop")


def test_token_env_carries_the_token_only_in_git_config_environment() -> None:
    env = promote.token_env("pat-secret")

    assert env["GIT_CONFIG_COUNT"] == "2"
    assert env["GIT_CONFIG_VALUE_0"] == ""
    assert env["GIT_CONFIG_VALUE_1"].startswith("AUTHORIZATION: basic ")
    assert "pat-secret" not in "".join(env.values())


class RejectingGit(promote.Git):
    def __init__(self, cwd: Path, reject: str) -> None:
        super().__init__(cwd)
        self.reject = reject

    def push(self, sha: str, branch: str, token: str | None = None) -> None:
        if branch.startswith(self.reject):
            raise subprocess.CalledProcessError(
                128, ["git", "push"], stderr="remote: Authorization: basic cGF0LXNlY3JldA=="
            )
        super().push(sha, branch, token)


def add_workflow_change(repo: Repo) -> None:
    sh(repo.other, "fetch", "-q", "origin")
    sh(repo.other, "checkout", "-q", "-B", "develop", "origin/develop")
    (repo.other / ".github" / "workflows").mkdir(parents=True)
    commit(repo.other, ".github/workflows/x.yml")
    sh(repo.other, "push", "-q", "origin", "develop")


def run_rejecting(repo: Repo, reject: str, gh: FakeGh) -> int:
    return run_steps(RejectingGit(repo.clone, reject), gh)


def test_a_rejected_temp_branch_push_names_the_branch_and_stops(
    repo: Repo, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("PROMOTE_TOKEN", "pat-secret")
    add_workflow_change(repo)
    main_before = repo.remote_sha("main")
    gh = FakeGh()

    assert run_rejecting(repo, "promote/", gh) == 1

    out = capsys.readouterr().out
    assert "push of promote/" in out and "was rejected" in out
    assert "pat-secret" not in out and "cGF0LXNlY3JldA" not in out and "Authorization" not in out
    assert gh.dispatched == []
    assert repo.remote_sha("main") == main_before


def test_a_rejected_final_push_names_main_and_does_not_dispatch_storybook(
    repo: Repo, monkeypatch, capsys
) -> None:
    monkeypatch.setenv("PROMOTE_TOKEN", "pat-secret")
    add_workflow_change(repo)
    main_before = repo.remote_sha("main")
    gh = FakeGh()

    assert run_rejecting(repo, "main", gh) == 1

    out = capsys.readouterr().out
    assert "push of main was rejected" in out
    assert "pat-secret" not in out and "cGF0LXNlY3JldA" not in out and "Authorization" not in out
    assert gh.deploys() == []
    assert all(not (w == "storybook.yml" and ref == "main") for w, ref, _ in gh.dispatched)
    assert repo.remote_sha("main") == main_before


def write_failing_gh(directory: Path, stderr: str) -> None:
    script = directory / "gh"
    script.write_text(
        f"#!/usr/bin/env python3\nimport sys\nsys.stderr.write({stderr!r})\nsys.exit(1)\n"
    )
    script.chmod(0o755)


def test_gh_cli_failure_prints_the_stderr_and_reraises(tmp_path: Path, monkeypatch, capsys) -> None:
    write_failing_gh(tmp_path, "HTTP 422: Workflow does not have 'workflow_dispatch' trigger\n")
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")

    with pytest.raises(subprocess.CalledProcessError):
        promote.GhCli("o/r").dispatch("storybook.yml", "promote/x", {})

    assert capsys.readouterr().out == (
        "gh workflow run failed: HTTP 422: Workflow does not have 'workflow_dispatch' trigger\n"
    )


@pytest.mark.parametrize("name", ["PROMOTE_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"])
def test_gh_cli_failure_scrubs_token_values(tmp_path: Path, monkeypatch, capsys, name: str) -> None:
    write_failing_gh(tmp_path, f"bad credentials {SCRUB_CLI_FAILURE}\n")
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    for other in ("PROMOTE_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(other, raising=False)
    monkeypatch.setenv(name, SCRUB_CLI_FAILURE)

    with pytest.raises(subprocess.CalledProcessError):
        promote.GhCli("o/r").dispatch("test.yml", "promote/x", {})

    out = capsys.readouterr().out
    assert SCRUB_CLI_FAILURE not in out
    assert out == "gh workflow run failed: bad credentials ***\n"


def test_a_failed_ci_dispatch_returns_1_and_leaves_the_temp_branch(repo: Repo, capsys) -> None:
    class FailingGh(FakeGh):
        def dispatch(self, workflow: str, ref: str, inputs: Mapping[str, str]) -> None:
            raise subprocess.CalledProcessError(1, "gh", stderr="boom")

    main_before = repo.remote_sha("main")

    assert go(repo, FailingGh()) == 1

    out = capsys.readouterr().out
    assert "dispatching test.yml on promote/" in out
    assert any(b.startswith("promote/") for b in repo.remote_branches())
    assert repo.remote_sha("main") == main_before


def test_a_failed_last_dispatch_cancels_the_earlier_runs_and_never_promotes(
    repo: Repo, capsys
) -> None:
    running = {w: ("in_progress", None) for w in promote.CI_WORKFLOWS}
    gh = FakeGh(outcomes=running, fail_ci_dispatch=frozenset({"storybook.yml"}))
    main_before = repo.remote_sha("main")

    assert go(repo, gh) == 1

    assert gh.ci_dispatches() == list(promote.CI_WORKFLOWS[:4])
    assert sorted(gh.cancelled) == [gh.run_id(w) for w in promote.CI_WORKFLOWS[:4]]
    assert gh.deploys() == []
    assert repo.remote_sha("main") == main_before
    assert any(b.startswith("promote/") for b in repo.remote_branches())
    assert "dispatching storybook.yml on promote/" in capsys.readouterr().out


def fake_secret(*parts: str) -> str:
    """Build a token-shaped test value at runtime so no source literal looks like a key."""
    return "".join(parts)


SCRUB_BASE = fake_secret("fake", "_", "long", "secret")
SCRUB_LONGER = SCRUB_BASE + "_x"
SCRUB_CLI = fake_secret("t", "ok", "-", "abc", "-", "1", "2345")
SCRUB_CLI_FAILURE = fake_secret("t", "ok", "-", "sec", "ret", "-", "123")


def set_tokens(monkeypatch, **tokens: str) -> None:
    for name in ("PROMOTE_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"):
        monkeypatch.delenv(name, raising=False)
    for name, value in tokens.items():
        monkeypatch.setenv(name, value)


def test_scrub_replaces_the_longest_overlapping_value_first(monkeypatch) -> None:
    set_tokens(monkeypatch, PROMOTE_TOKEN=SCRUB_BASE, GH_TOKEN=SCRUB_LONGER)

    assert promote.scrub(f"{SCRUB_LONGER} and {SCRUB_BASE}") == "*** and ***"


@pytest.mark.parametrize("value", ["", "   ", "1", "short", "  abc  "])
def test_scrub_ignores_blank_and_short_values(monkeypatch, value: str) -> None:
    set_tokens(monkeypatch, GH_TOKEN=value)

    assert promote.scrub("bad credentials abc 1 2") == "bad credentials abc 1 2"


def test_a_failed_cancel_prints_a_scrubbed_message_once(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    write_failing_gh(tmp_path, f"denied {SCRUB_CLI}\n")
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    set_tokens(monkeypatch, GH_TOKEN=SCRUB_CLI)

    promote.cancel_unfinished(promote.GhCli("o/r"), [promote.Run(7, "in_progress", None)])

    out = capsys.readouterr().out
    assert SCRUB_CLI not in out
    assert out.count("denied") == 1
    assert "could not cancel run 7" in out


def test_scrub_redacts_base64_tokens_and_authorization_headers(monkeypatch) -> None:
    secret = fake_secret("ghp", "_", "app", "secret", "999")
    set_tokens(monkeypatch, PROMOTE_TOKEN=secret)
    raw_b64 = base64.b64encode(secret.encode()).decode()
    x_access_b64 = base64.b64encode(f"x-access-token:{secret}".encode()).decode()

    scrubbed = promote.scrub(
        f"Authorization: Bearer another-token\n"
        f"authorization: basic {x_access_b64}\n"
        f"{raw_b64} {secret} keep-me"
    )

    assert scrubbed == "***\n***\n*** *** keep-me"


@pytest.mark.parametrize("name", ["PROMOTE_TOKEN", "GH_TOKEN", "GITHUB_TOKEN"])
def test_push_reported_prints_scrubbed_rejection_diagnostics(
    tmp_path: Path, monkeypatch, capsys, name: str
) -> None:
    secret = fake_secret("gh", "s_", "app_", "token", "_12345")
    set_tokens(monkeypatch, **{name: secret})
    raw_b64 = base64.b64encode(secret.encode()).decode()
    x_access_b64 = base64.b64encode(f"x-access-token:{secret}".encode()).decode()

    class DiagnosticRejectingGit(promote.Git):
        def push(self, sha: str, branch: str, token: str | None = None) -> None:
            raise subprocess.CalledProcessError(
                1,
                ["git", "push"],
                stderr=(
                    "remote: refusing to allow an integration to update workflow\n"
                    f"remote: Authorization: basic {x_access_b64}\n"
                    f"remote: raw={secret} b64={raw_b64} x={x_access_b64}\n"
                ),
            )

    assert (
        promote.push_reported(DiagnosticRejectingGit(tmp_path), "deadbeef", "main", secret) is False
    )

    out = capsys.readouterr().out
    assert "push of main was rejected: " in out
    assert "remote: refusing to allow an integration to update workflow" in out
    assert "remote: ***" in out
    assert "remote: raw=*** b64=*** x=***" in out
    assert secret not in out
    assert raw_b64 not in out
    assert x_access_b64 not in out
    assert "Authorization" not in out and "authorization" not in out


@pytest.mark.parametrize("stderr", [None, "", "   \n  "])
def test_push_reported_falls_back_cleanly_when_stderr_is_empty(
    tmp_path: Path, capsys, stderr: str | None
) -> None:
    class SilentRejectingGit(promote.Git):
        def push(self, sha: str, branch: str, token: str | None = None) -> None:
            raise subprocess.CalledProcessError(1, ["git", "push"], stderr=stderr)

    assert promote.push_reported(SilentRejectingGit(tmp_path), "deadbeef", "main", None) is False
    assert capsys.readouterr().out == "push of main was rejected\n"


@pytest.mark.parametrize(
    "stderr",
    [
        "HTTP 500",
        "http 502",
        "HTTP 503",
        "HTTP 504",
        "502 Bad Gateway",
        "503 Service Unavailable",
        "504 Gateway Timeout",
        "gh: Server Error (HTTP 502)",
        "Server Error (HTTP 5",
        "read: Connection Reset by peer",
        "unexpected EOF",
        "eof",
        "request timed out",
        "dial tcp 198.51.100.6:443: i/o timeout",
        "net/http: TLS handshake timeout",
        "Temporary failure in name resolution",
        "dial tcp: lookup api.github.com: no such host",
    ],
)
def test_is_transient_gh_error_matches_5xx_and_transport_errors(stderr: str) -> None:
    assert promote.is_transient_gh_error(stderr) is True


@pytest.mark.parametrize(
    "stderr",
    [
        "",
        "   \n",
        "HTTP 401: Bad credentials",
        "HTTP 403: Resource not accessible by integration",
        "HTTP 404: Not Found",
        "HTTP 422: Workflow does not have 'workflow_dispatch' trigger",
        "boom",
        "run 502 failed",
    ],
)
def test_is_transient_gh_error_rejects_permanent_and_non_transient_errors(stderr: str) -> None:
    assert promote.is_transient_gh_error(stderr) is False


def write_flaky_gh(
    directory: Path, state_file: Path, failures: list[str], success_body: str
) -> None:
    script = directory / "gh"
    script.write_text(
        "#!/usr/bin/env python3\n"
        "import json, os, sys\n"
        f"state_file = {str(state_file)!r}\n"
        f"failures = {failures!r}\n"
        f"success_body = {success_body!r}\n"
        "with open(os.environ['GH_LOG'], 'a') as log:\n"
        "    log.write(json.dumps(sys.argv[1:]) + '\\n')\n"
        "count = int(open(state_file).read()) if os.path.exists(state_file) else 0\n"
        "with open(state_file, 'w') as fh:\n"
        "    fh.write(str(count + 1))\n"
        "if count < len(failures):\n"
        "    sys.stderr.write(failures[count] + '\\n')\n"
        "    sys.exit(1)\n"
        "sys.stdout.write(success_body)\n"
    )
    script.chmod(0o755)


def test_gh_cli_runs_retries_transient_502_with_backoff_and_scrubs_logs(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    runs_body = json.dumps(
        {
            "workflow_runs": [
                {"id": 11, "status": "completed", "conclusion": "success", "created_at": "1"}
            ]
        }
    )
    state = tmp_path / "count.txt"
    log = tmp_path / "gh.log"
    write_flaky_gh(
        tmp_path,
        state,
        [f"HTTP 502 Bad Gateway token={SCRUB_CLI}", f"503 Service Unavailable token={SCRUB_CLI}"],
        runs_body,
    )
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("GH_LOG", str(log))
    set_tokens(monkeypatch, GH_TOKEN=SCRUB_CLI)
    fake_clock = FakeClock()
    clock = promote.Clock(sleep=fake_clock.sleep, now=fake_clock.now, epoch=lambda: EPOCH)
    gh = promote.GhCli("o/r", clock=clock)

    found = gh.runs("test.yml", "promote/x", "abc")

    assert found == [promote.Run(11, "completed", "success")]
    assert fake_clock.sleeps == [2.0, 4.0]
    assert len(log.read_text().splitlines()) == 3
    out = capsys.readouterr().out
    assert SCRUB_CLI not in out
    assert (
        "gh api repos/o/r/actions/workflows/test.yml/runs transient failure (attempt 1/5): HTTP 502 Bad Gateway token=***; retrying in 2s"
        in out
    )
    assert (
        "gh api repos/o/r/actions/workflows/test.yml/runs transient failure (attempt 2/5): 503 Service Unavailable token=***; retrying in 4s"
        in out
    )


def test_gh_cli_jobs_retries_transient_502_with_backoff(tmp_path: Path, monkeypatch) -> None:
    jobs_body = json.dumps([{"jobs": [{"name": "pytest", "conclusion": "success"}]}])
    state = tmp_path / "count.txt"
    log = tmp_path / "gh.log"
    write_flaky_gh(
        tmp_path,
        state,
        ["HTTP 502 Bad Gateway", "net/http: TLS handshake timeout"],
        jobs_body,
    )
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("GH_LOG", str(log))
    fake_clock = FakeClock()
    clock = promote.Clock(sleep=fake_clock.sleep, now=fake_clock.now, epoch=lambda: EPOCH)
    gh = promote.GhCli("o/r", clock=clock)

    jobs = gh.jobs(7)

    assert jobs == [promote.Job("pytest", "success")]
    assert fake_clock.sleeps == [2.0, 4.0]
    assert len(log.read_text().splitlines()) == 3


@pytest.mark.parametrize("stderr", ["HTTP 403: Forbidden", "HTTP 404: Not Found"])
def test_gh_cli_runs_does_not_retry_permanent_4xx(tmp_path: Path, monkeypatch, stderr: str) -> None:
    log = tmp_path / "gh.log"
    write_flaky_gh(tmp_path, tmp_path / "count.txt", [stderr, stderr], "{}")
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("GH_LOG", str(log))
    fake_clock = FakeClock()
    clock = promote.Clock(sleep=fake_clock.sleep, now=fake_clock.now, epoch=lambda: EPOCH)
    gh = promote.GhCli("o/r", clock=clock)

    with pytest.raises(subprocess.CalledProcessError):
        gh.runs("test.yml", "promote/x", "abc")

    assert fake_clock.sleeps == []
    assert len(log.read_text().splitlines()) == 1


def test_gh_cli_dispatch_and_cancel_never_retry_on_502(tmp_path: Path, monkeypatch) -> None:
    log = tmp_path / "gh.log"
    write_flaky_gh(tmp_path, tmp_path / "count.txt", ["HTTP 502", "HTTP 502"], "")
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("GH_LOG", str(log))
    fake_clock = FakeClock()
    clock = promote.Clock(sleep=fake_clock.sleep, now=fake_clock.now, epoch=lambda: EPOCH)
    gh = promote.GhCli("o/r", clock=clock)

    with pytest.raises(subprocess.CalledProcessError):
        gh.dispatch("test.yml", "promote/x", {})
    with pytest.raises(subprocess.CalledProcessError):
        gh.cancel(7)

    assert fake_clock.sleeps == []
    assert len(log.read_text().splitlines()) == 2


def test_gh_cli_runs_stops_after_retries_exhausted_and_reraises(
    tmp_path: Path, monkeypatch, capsys
) -> None:
    log = tmp_path / "gh.log"
    write_flaky_gh(
        tmp_path,
        tmp_path / "count.txt",
        ["HTTP 502", "HTTP 502", "HTTP 502", "HTTP 502"],
        "{}",
    )
    monkeypatch.setenv("PATH", f"{tmp_path}:{os.environ['PATH']}")
    monkeypatch.setenv("GH_LOG", str(log))
    fake_clock = FakeClock()
    clock = promote.Clock(sleep=fake_clock.sleep, now=fake_clock.now, epoch=lambda: EPOCH)
    gh = promote.GhCli("o/r", clock=clock, retries=2, retry_delay=2.0)

    with pytest.raises(subprocess.CalledProcessError):
        gh.runs("test.yml", "promote/x", "abc")

    assert fake_clock.sleeps == [2.0, 4.0]
    assert len(log.read_text().splitlines()) == 3
    out = capsys.readouterr().out
    assert "attempt 1/3" in out
    assert "attempt 2/3" in out
    assert "gh api repos/o/r/actions/workflows/test.yml/runs failed: HTTP 502" in out


def test_wait_for_runs_rides_out_transient_errors_and_resets_counter_on_healthy_poll(
    monkeypatch, capsys
) -> None:
    set_tokens(monkeypatch, GH_TOKEN=SCRUB_CLI)
    poll_cycle = 0

    class FlakyPollGh(FakeGh):
        def runs(self, workflow: str, branch: str, head_sha: str) -> list:
            if workflow == promote.CI_WORKFLOWS[0]:
                nonlocal poll_cycle
                poll_cycle += 1
            # Polls 1 & 2 fail transiently, poll 3 is healthy (in_progress),
            # polls 4 & 5 fail transiently again (proving counter reset), poll 6 completes.
            if poll_cycle in {1, 2, 4, 5}:
                raise subprocess.CalledProcessError(
                    1, ["gh"], stderr=f"HTTP 502 Bad Gateway {SCRUB_CLI}"
                )
            status, conclusion = ("in_progress", None) if poll_cycle == 3 else GREEN
            return [promote.Run(self.run_id(workflow), status, conclusion)]

    gh = FlakyPollGh()
    fake_clock = FakeClock()
    clock = promote.Clock(sleep=fake_clock.sleep, now=fake_clock.now, epoch=lambda: EPOCH)

    problems = promote.wait_for_runs(
        gh, "promote/x", "abc", REQUIRED, timeout=600, interval=60, clock=clock
    )

    assert problems == []
    assert poll_cycle == 6
    assert fake_clock.sleeps == [60, 60, 60, 60, 60]
    out = capsys.readouterr().out
    assert SCRUB_CLI not in out
    assert "transient poll failure (1/3): HTTP 502 Bad Gateway ***; retrying in 60s" in out
    assert "transient poll failure (2/3): HTTP 502 Bad Gateway ***; retrying in 60s" in out


def test_wait_for_runs_raises_immediately_on_permanent_403() -> None:
    class ForbiddenGh(FakeGh):
        def runs(self, workflow: str, branch: str, head_sha: str) -> list:
            raise subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 403: Forbidden")

    fake_clock = FakeClock()
    clock = promote.Clock(sleep=fake_clock.sleep, now=fake_clock.now, epoch=lambda: EPOCH)

    with pytest.raises(subprocess.CalledProcessError):
        promote.wait_for_runs(
            ForbiddenGh(), "promote/x", "abc", REQUIRED, timeout=600, interval=60, clock=clock
        )

    assert fake_clock.sleeps == []


def test_wait_for_runs_raises_after_max_consecutive_poll_errors() -> None:
    attempts = 0

    class Always502Gh(FakeGh):
        def runs(self, workflow: str, branch: str, head_sha: str) -> list:
            nonlocal attempts
            attempts += 1
            raise subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 502")

    fake_clock = FakeClock()
    clock = promote.Clock(sleep=fake_clock.sleep, now=fake_clock.now, epoch=lambda: EPOCH)

    with pytest.raises(subprocess.CalledProcessError):
        promote.wait_for_runs(
            Always502Gh(), "promote/x", "abc", REQUIRED, timeout=600, interval=60, clock=clock
        )

    assert attempts == promote.MAX_POLL_ERRORS
    assert fake_clock.sleeps == [60, 60]


def test_wait_for_runs_raises_on_transient_poll_error_once_deadline_expires() -> None:
    class Always502Gh(FakeGh):
        def runs(self, workflow: str, branch: str, head_sha: str) -> list:
            raise subprocess.CalledProcessError(1, ["gh"], stderr="HTTP 502")

    fake_clock = FakeClock()
    clock = promote.Clock(sleep=fake_clock.sleep, now=fake_clock.now, epoch=lambda: EPOCH)

    with pytest.raises(subprocess.CalledProcessError):
        promote.wait_for_runs(
            Always502Gh(), "promote/x", "abc", REQUIRED, timeout=60, interval=60, clock=clock
        )

    assert fake_clock.sleeps == [60]
