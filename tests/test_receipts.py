"""Receipts ledger and local merge gate, run against a throwaway git repo and a stub `gh`."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from collections.abc import Callable
from pathlib import Path

import pytest

from script_loader import load_script

receipts = load_script("receipts", register=True)

HEAD = "a" * 40
OTHER_HEAD = "b" * 40
REPO = "octo/studio"
PR = 7
REQUIRED = receipts.branches.load().required_jobs

GH_STUB = f"""#!{sys.executable}
import os, sys
from pathlib import Path

key = sys.argv[2].replace("/", "__")
fixture = Path(os.environ["RECEIPTS_GH_FIXTURES"]) / key
if not fixture.is_file():
    sys.stderr.write("HTTP 404: " + sys.argv[2])
    sys.exit(1)
sys.stdout.write(fixture.read_text())
"""

Run = Callable[..., tuple[int, str, str]]


class Gh:
    def __init__(self, fixtures: Path) -> None:
        self.fixtures = fixtures

    def pull(self, *, head: str = HEAD, state: str = "open", draft: bool = False) -> None:
        body = {"state": state, "draft": draft, "merged": False, "head": {"sha": head}}
        self._write(f"repos/{REPO}/pulls/{PR}", json.dumps(body))

    def checks(self, runs: list[tuple[int, str, str, str, str]], head: str = HEAD) -> None:
        lines = [
            "\t".join((str(i), name, status, concl, app)) for i, name, status, concl, app in runs
        ]
        self._write(
            f"repos/{REPO}/commits/{head}/check-runs", "".join(f"{line}\n" for line in lines)
        )

    def green(self) -> None:
        self.checks(
            [
                (i, job, "completed", "success", "github-actions")
                for i, job in enumerate(REQUIRED, 1)
            ]
        )

    def _write(self, path: str, text: str) -> None:
        (self.fixtures / path.replace("/", "__")).write_text(text)


@pytest.fixture
def repo(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    work = tmp_path / "work"
    work.mkdir()
    subprocess.run(["git", "init", "-q"], cwd=work, check=True)
    subprocess.run(
        ["git", "remote", "add", "origin", f"git@github.com:{REPO}.git"], cwd=work, check=True
    )
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    stub = bin_dir / "gh"
    stub.write_text(GH_STUB)
    stub.chmod(stub.stat().st_mode | stat.S_IEXEC)
    fixtures = tmp_path / "fixtures"
    fixtures.mkdir()
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("RECEIPTS_GH_FIXTURES", str(fixtures))
    monkeypatch.chdir(work)
    return work


@pytest.fixture
def gh(repo: Path, tmp_path: Path) -> Gh:
    client = Gh(tmp_path / "fixtures")
    client.pull()
    client.green()
    return client


@pytest.fixture
def run(repo: Path, capsys: pytest.CaptureFixture[str]) -> Run:
    def call(*argv: str) -> tuple[int, str, str]:
        capsys.readouterr()
        code = receipts.main([str(a) for a in argv])
        captured = capsys.readouterr()
        return code, captured.out, captured.err

    return call


def ledger_file(repo: Path, issue: int = 1) -> Path:
    return repo / ".git" / "receipts" / f"{issue}.jsonl"


def lines(repo: Path, issue: int = 1) -> list[str]:
    return ledger_file(repo, issue).read_text().splitlines()


def step(run: Run, name: str, agent: str, result: str = "done", issue: int = 1) -> None:
    code, _, err = run(
        "step", issue, name, "--agent", agent, "--evidence", "commit:abc1234", "--result", result
    )
    assert code == 0, err


def lane(
    run: Run,
    repo: Path,
    name: str,
    focus: str,
    agent: str,
    result: str = "PASS",
    *,
    text: str | None = None,
    head: str = HEAD,
) -> tuple[int, str, str]:
    out = repo / f"out-{name}-{focus}-{agent}-{head[:4]}.txt"
    out.write_text(text if text is not None else f"{name} {focus} by {agent}\n")
    return run(
        "lane", 1, "--head", head, "--lane", name, "--focus", focus, "--agent", agent,
        "--result", result, "--output", out,
    )  # fmt: skip


def log_steps(run: Run, *, skip: tuple[str, ...] = ()) -> None:
    assert run("claim", 1, "--playbook", "feature", "--agent", "impl-agent")[0] == 0
    for name in ("bound", "how", "architect", "implement", "self-proof"):
        if name not in skip:
            step(run, name, "impl-agent" if name in ("implement", "self-proof") else "planner")
    for name in ("deslop", "no-comments", "interrogate", "swarm"):
        if name not in skip:
            step(run, name, "reviewer")


def ok_lane(run: Run, repo: Path, name: str, focus: str, agent: str) -> None:
    code, _, err = lane(run, repo, name, focus, agent)
    assert code == 0, err


def full_ledger(run: Run, repo: Path) -> None:
    log_steps(run)
    ok_lane(run, repo, "gates", "main", "lane-gates")
    ok_lane(run, repo, "live", "main", "lane-live")
    ok_lane(run, repo, "regression", "main", "lane-regression")
    ok_lane(run, repo, "audit", "security", "lane-audit-a")
    ok_lane(run, repo, "audit", "design", "lane-audit-b")


def gate(run: Run, head: str = HEAD) -> tuple[int, str, str]:
    return run("gate", 1, "--pr", PR, "--head", head)


def reasons(err: str) -> list[str]:
    return [line.removeprefix("REFUSE: ") for line in err.splitlines()]


def test_full_pass_appends_a_gate_row_and_prints_the_expected_head(
    run: Run, repo: Path, gh: Gh
) -> None:
    full_ledger(run, repo)
    tip = json.loads(lines(repo)[-1])["hash"]

    code, out, err = gate(run)

    assert (code, err) == (0, "")
    assert out.splitlines() == [
        f"expectedHeadSha={HEAD}",
        f"required_jobs={','.join(REQUIRED)}",
        "rows=16",
    ]
    last = json.loads(lines(repo)[-1])
    assert (last["kind"], last["head"], last["result"]) == ("gate", HEAD, f"PASS tip={tip}")
    assert run("verify", 1)[1] == "OK: 16 rows verified\n"


def test_a_refused_gate_appends_nothing(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.pull(draft=True)
    before = lines(repo)

    assert gate(run)[0] == 1
    assert lines(repo) == before


def test_an_edited_row_breaks_the_chain(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    path = ledger_file(repo)
    path.write_text(path.read_text().replace('"result": "PASS"', '"result": "PASS+NOTES"', 1))

    code, _, err = gate(run)

    assert code == 1
    assert "row 11: hash mismatch, row was edited" in reasons(err)


def test_a_deleted_tail_row_leaves_the_lanes_short(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    path = ledger_file(repo)
    path.write_text("\n".join(lines(repo)[:-1]) + "\n")

    code, _, err = gate(run)

    assert code == 1
    assert "audit needs 2 distinct focus values, found 1" in reasons(err)


def test_a_deleted_middle_row_is_a_gap(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    kept = lines(repo)
    ledger_file(repo).write_text("\n".join(kept[:3] + kept[4:]) + "\n")

    code, _, err = run("verify", 1)

    assert code == 1
    assert "row 4: n is 5, expected 4" in reasons(err)


def test_a_changed_evidence_file_is_caught(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    row = json.loads(lines(repo)[10])
    sha = row["evidence"]["sha256"]
    (repo / ".git" / "receipts" / "1" / sha).write_text("rewritten after the fact\n")

    code, _, err = gate(run)

    assert code == 1
    assert f"row 11: evidence file {sha} changed" in reasons(err)


def test_a_missing_evidence_file_is_caught(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    sha = json.loads(lines(repo)[10])["evidence"]["sha256"]
    (repo / ".git" / "receipts" / "1" / sha).unlink()

    assert f"row 11: evidence file {sha} is missing" in reasons(run("verify", 1)[2])


def test_a_head_that_moved_on_the_pr_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.pull(head=OTHER_HEAD)

    code, _, err = gate(run)

    assert code == 1
    assert reasons(err) == [f"PR #{PR} head is {OTHER_HEAD}, not {HEAD}"]


def test_a_draft_pr_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.pull(draft=True)

    assert reasons(gate(run)[2]) == [f"PR #{PR} is a draft"]


def test_a_pending_rerun_hides_an_older_success(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    runs = [(i, job, "completed", "success", "github-actions") for i, job in enumerate(REQUIRED, 1)]
    runs.append((99, REQUIRED[0], "in_progress", "", "github-actions"))
    gh.checks(runs)

    assert reasons(gate(run)[2]) == [f"required check {REQUIRED[0]} is in_progress"]


def test_a_failed_required_check_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.checks(
        [(1, REQUIRED[0], "completed", "failure", "github-actions")]
        + [
            (i, job, "completed", "success", "github-actions")
            for i, job in enumerate(REQUIRED[1:], 2)
        ]
    )

    assert reasons(gate(run)[2]) == [f"required check {REQUIRED[0]} is failure"]


def test_a_missing_required_check_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.checks(
        [
            (i, job, "completed", "success", "github-actions")
            for i, job in enumerate(REQUIRED[1:], 1)
        ]
    )

    assert reasons(gate(run)[2]) == [f"required check {REQUIRED[0]} is missing"]


def test_a_same_named_run_from_another_app_is_ignored(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    runs = [
        (i, job, "completed", "success", "github-actions") for i, job in enumerate(REQUIRED[1:], 1)
    ]
    runs.append((99, REQUIRED[0], "completed", "success", "some-other-app"))
    gh.checks(runs)

    assert reasons(gate(run)[2]) == [f"required check {REQUIRED[0]} is missing"]


def test_a_missing_step_refuses(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run, skip=("how",))
    for name, focus, agent in (
        ("gates", "main", "lane-gates"),
        ("live", "main", "lane-live"),
        ("regression", "main", "lane-regression"),
        ("audit", "security", "lane-audit-a"),
        ("audit", "design", "lane-audit-b"),
    ):
        ok_lane(run, repo, name, focus, agent)

    code, _, err = gate(run)

    assert code == 1
    assert reasons(err) == ["missing step: how"]


def test_an_optional_step_is_not_required_and_either_alternative_counts(
    run: Run, repo: Path, gh: Gh
) -> None:
    assert run("claim", 1, "--playbook", "feature", "--agent", "impl-agent")[0] == 0
    for name in ("bound", "how", "arena", "implement", "self-proof"):
        step(run, name, "impl-agent" if name == "implement" else "planner")
    for name in ("deslop", "no-comments", "interrogate", "swarm"):
        step(run, name, "reviewer")
    for name, focus, agent in (
        ("gates", "main", "lane-gates"),
        ("live", "main", "lane-live"),
        ("regression", "main", "lane-regression"),
        ("audit", "security", "lane-audit-a"),
        ("audit", "design", "lane-audit-b"),
    ):
        ok_lane(run, repo, name, focus, agent)

    assert gate(run)[0] == 0


def test_a_step_logged_after_the_first_lane_does_not_count(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run, skip=("swarm",))
    ok_lane(run, repo, "gates", "main", "lane-gates")
    step(run, "swarm", "reviewer")

    assert "missing step: swarm" in reasons(gate(run)[2])


def test_only_ui_proof_and_lab_may_be_skipped(run: Run, repo: Path) -> None:
    assert run("claim", 1, "--playbook", "feature", "--agent", "impl-agent")[0] == 0

    code, _, err = run(
        "step", 1, "deslop", "--agent", "a", "--evidence", "commit:abc1234",
        "--result", "skipped: not needed this time around",
    )  # fmt: skip
    assert (code, reasons(err)) == (1, ["step deslop may not be skipped"])

    code, _, err = run(
        "step", 1, "lab", "--agent", "a", "--evidence", "commit:abc1234", "--result", "skipped: no"
    )
    assert (code, reasons(err)) == (1, ["skip of lab needs a reason of at least 12 characters"])

    step(run, "lab", "a", "skipped: no audio change in this diff")


def test_a_forged_illegal_skip_is_caught_at_the_gate(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    forged = receipts.Draft("step", "swarm", "reviewer", "skipped: because we felt like it")
    receipts.append(receipts.open_ledger(1), lambda rows: forged)

    assert "step swarm may not be skipped" in reasons(gate(run)[2])


def test_reserved_step_names_are_refused(run: Run, repo: Path) -> None:
    assert run("claim", 1, "--playbook", "feature", "--agent", "impl-agent")[0] == 0

    for name in ("claim", "gate"):
        code, _, err = run(
            "step", 1, name, "--agent", "a", "--evidence", "commit:abc1234", "--result", "x"
        )
        assert (code, reasons(err)) == (1, [f"step name {name} is reserved"])


def test_a_step_needs_a_claim_and_real_evidence(run: Run, repo: Path) -> None:
    code, _, err = run(
        "step", 1, "bound", "--agent", "a", "--evidence", "commit:abc1234", "--result", "x"
    )
    assert (code, reasons(err)) == (1, ["row 1 must be a claim; run `claim` first"])

    assert run("claim", 1, "--playbook", "feature", "--agent", "impl-agent")[0] == 0
    code, _, err = run(
        "step", 1, "bound", "--agent", "a", "--evidence", "nowhere.txt", "--result", "x"
    )
    assert code == 1
    assert "nowhere.txt is not a non-empty file" in err


def test_the_implementer_may_not_run_a_lane(run: Run, repo: Path) -> None:
    log_steps(run)

    code, _, err = lane(run, repo, "audit", "security", "Impl_Agent")

    assert (code, reasons(err)) == (
        1,
        ["agent Impl_Agent implemented this issue and may not run a lane"],
    )


def test_a_forged_implementer_audit_is_caught_at_the_gate(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    forged = receipts.Draft(
        "lane", "audit", "impl-agent", "PASS", focus="perf", head=HEAD,
        evidence=receipts.open_ledger(1).store(repo / "out-gates-main-lane-gates-aaaa.txt"),
    )  # fmt: skip
    receipts.append(receipts.open_ledger(1), lambda rows: forged)

    assert "implementer impl-agent also ran lane audit/perf" in reasons(gate(run)[2])


def test_the_implementer_may_not_review_their_own_work(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run)
    step(run, "deslop", "impl-agent")
    for name, focus, agent in (
        ("gates", "main", "lane-gates"),
        ("live", "main", "lane-live"),
        ("regression", "main", "lane-regression"),
        ("audit", "security", "lane-audit-a"),
        ("audit", "design", "lane-audit-b"),
    ):
        ok_lane(run, repo, name, focus, agent)

    assert "implementer impl-agent also logged step deslop" in reasons(gate(run)[2])


def test_an_agent_cannot_serve_two_heads(run: Run, repo: Path) -> None:
    log_steps(run)
    ok_lane(run, repo, "gates", "main", "lane-gates")

    code, _, err = lane(run, repo, "live", "main", "Lane-Gates", head=OTHER_HEAD)

    assert code == 1
    assert reasons(err) == [f"agent Lane-Gates already has row 11 at head {HEAD}"]


def test_a_duplicate_output_is_refused_even_with_different_whitespace(run: Run, repo: Path) -> None:
    log_steps(run)
    assert lane(run, repo, "gates", "main", "lane-gates", text="all  green\nnothing else\n")[0] == 0

    code, _, err = lane(run, repo, "live", "main", "lane-live", text="all green nothing   else")

    assert (code, reasons(err)) == (1, ["output duplicates row 11 (gates/main) at this head"])


def test_a_lane_warns_about_steps_not_yet_logged(run: Run, repo: Path) -> None:
    assert run("claim", 1, "--playbook", "feature", "--agent", "impl-agent")[0] == 0

    code, _, err = lane(run, repo, "gates", "main", "lane-gates")

    assert code == 0
    assert err.strip() == (
        "WARN: steps not yet logged: bound, how, architect|arena, implement, self-proof, "
        "deslop, no-comments, interrogate, swarm"
    )


def test_one_audit_focus_is_not_enough(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run)
    ok_lane(run, repo, "gates", "main", "lane-gates")
    ok_lane(run, repo, "live", "main", "lane-live")
    ok_lane(run, repo, "regression", "main", "lane-regression")
    ok_lane(run, repo, "audit", "security", "lane-audit-a")

    assert reasons(gate(run)[2]) == ["audit needs 2 distinct focus values, found 1"]


def test_a_fail_superseded_by_a_pass_still_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    assert lane(run, repo, "gates", "main", "lane-failed", "FAIL")[0] == 0
    ok_lane(run, repo, "gates", "main", "lane-fresh")

    code, _, err = gate(run)

    assert code == 1
    assert reasons(err) == ["FAIL at head: gates/main (row 16)"]


def test_an_error_rerun_by_a_fresh_agent_passes(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run)
    assert lane(run, repo, "gates", "main", "lane-flaky", "ERROR")[0] == 0
    ok_lane(run, repo, "gates", "main", "lane-fresh")
    ok_lane(run, repo, "live", "main", "lane-live")
    ok_lane(run, repo, "regression", "main", "lane-regression")
    ok_lane(run, repo, "audit", "security", "lane-audit-a")
    ok_lane(run, repo, "audit", "design", "lane-audit-b")

    assert gate(run)[0] == 0


def test_an_unresolved_error_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    assert lane(run, repo, "gates", "main", "lane-flaky", "ERROR")[0] == 0

    assert reasons(gate(run)[2]) == ["gates/main latest result is ERROR (row 16)"]


def test_an_error_rerun_by_the_same_agent_refuses(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run)
    assert lane(run, repo, "gates", "main", "lane-gates", "ERROR")[0] == 0
    assert lane(run, repo, "gates", "main", "lane-gates", text="second try, green")[0] == 0
    ok_lane(run, repo, "live", "main", "lane-live")
    ok_lane(run, repo, "regression", "main", "lane-regression")
    ok_lane(run, repo, "audit", "security", "lane-audit-a")
    ok_lane(run, repo, "audit", "design", "lane-audit-b")

    assert reasons(gate(run)[2]) == ["agent lane-gates has lane rows 11 and 12 at head"]


def test_every_reason_is_reported_together(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run, skip=("how",))
    gh.pull(draft=True)
    gh.checks([])

    code, _, err = gate(run)

    assert code == 1
    assert reasons(err)[:2] == ["missing step: how", "no gates lane at head"]
    assert f"PR #{PR} is a draft" in reasons(err)
    assert f"required check {REQUIRED[0]} is missing" in reasons(err)


def test_claim_is_idempotent(run: Run, repo: Path) -> None:
    assert run("claim", 1, "--playbook", "feature", "--agent", "impl-agent")[0] == 0
    code, out, _ = run("claim", 1, "--playbook", "feature", "--agent", "someone-else")

    assert (code, out) == (0, "issue 1 is already claimed as feature\n")
    assert len(lines(repo)) == 1


def test_a_second_claim_with_another_playbook_refuses(run: Run, repo: Path) -> None:
    assert run("claim", 1, "--playbook", "feature", "--agent", "impl-agent")[0] == 0

    code, _, err = run("claim", 1, "--playbook", "bug-fix", "--agent", "impl-agent")

    assert (code, reasons(err)) == (1, ["issue 1 row 1 is claim feature, not claim bug-fix"])
    assert len(lines(repo)) == 1


def test_an_unknown_playbook_is_a_usage_error(run: Run, repo: Path) -> None:
    code, _, err = run("claim", 1, "--playbook", "yolo", "--agent", "a")

    assert code == 2
    assert err.startswith("error: unknown playbook yolo")
    assert not ledger_file(repo).exists()


def test_a_gate_without_a_ledger_says_so(run: Run, repo: Path, gh: Gh) -> None:
    code, _, err = gate(run)

    assert code == 1
    assert reasons(err)[:2] == [
        "no ledger for issue 1",
        "row 1 is not a claim with a known playbook",
    ]


def test_a_broken_chain_refuses_new_rows(run: Run, repo: Path) -> None:
    log_steps(run)
    path = ledger_file(repo)
    path.write_text(path.read_text().replace("planner", "intruder", 1))

    code, _, err = run(
        "step", 1, "pin", "--agent", "a", "--evidence", "commit:abc1234", "--result", "x"
    )

    assert code == 1
    assert reasons(err) == ["ledger is broken, not appending: row 2: hash mismatch, row was edited"]


def test_an_unparseable_line_is_reported(run: Run, repo: Path) -> None:
    log_steps(run)
    with ledger_file(repo).open("a") as handle:
        handle.write("not json\n")

    assert reasons(run("verify", 1)[2]) == ["line 11: unparseable"]


def test_a_gh_failure_is_a_usage_error_and_never_a_pass(run: Run, repo: Path) -> None:
    full_ledger(run, repo)
    before = lines(repo)

    code, _, err = gate(run)

    assert code == 2
    assert err.startswith(f"error: gh api repos/{REPO}/pulls/{PR} failed")
    assert lines(repo) == before


def test_show_prints_rows_and_the_local_verdict_without_gh(run: Run, repo: Path) -> None:
    full_ledger(run, repo)

    code, out, _ = run("show", 1)

    assert code == 0
    assert out.endswith("gate (local checks only): would pass\n")
    assert "claim" in out.splitlines()[0]


def test_show_lists_what_the_gate_would_refuse(run: Run, repo: Path) -> None:
    log_steps(run, skip=("how",))

    _, out, _ = run("show", 1)

    assert "gate (local checks only): would refuse" in out
    assert "  missing step: how" in out


def test_the_ledger_is_shared_by_every_worktree_of_a_clone(
    run: Run, repo: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    subprocess.run(
        [
            "git",
            "-c",
            "user.name=t",
            "-c",
            "user.email=t@t",
            "commit",
            "-q",
            "--allow-empty",
            "-m",
            "i",
        ],
        cwd=repo,
        check=True,
    )
    linked = tmp_path / "linked"
    subprocess.run(["git", "worktree", "add", "-q", str(linked)], cwd=repo, check=True)
    assert run("claim", 1, "--playbook", "feature", "--agent", "impl-agent")[0] == 0

    monkeypatch.chdir(linked)

    assert run("verify", 1)[1] == "OK: 1 rows verified\n"


def test_origin_repo_reads_https_and_ssh_remotes(repo: Path) -> None:
    assert receipts.origin_repo() == REPO
    subprocess.run(
        ["git", "remote", "set-url", "origin", f"https://github.com/{REPO}.git"],
        cwd=repo,
        check=True,
    )
    assert receipts.origin_repo() == REPO
