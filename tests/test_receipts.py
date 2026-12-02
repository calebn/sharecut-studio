"""Receipts ledger and local merge gate, run against a throwaway git repo and a stub `gh`."""

from __future__ import annotations

import json
import os
import stat
import subprocess
import sys
from collections.abc import Callable
from dataclasses import replace
from pathlib import Path

import pytest

from script_loader import load_script

receipts = load_script("receipts", register=True)

HEAD = "a" * 40
OTHER_HEAD = "b" * 40
REPO = "octo/studio"
PR = 7
REQUIRED = receipts.branches.load().required_jobs
BASE = receipts.branches.load().base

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
Check = tuple[int, str, str, str, str]
LANE_PLAN = (
    ("gates", "main", "lane-gates"),
    ("live", "main", "lane-live"),
    ("regression", "main", "lane-regression"),
    ("audit", "security", "lane-audit-a"),
    ("audit", "design", "lane-audit-b"),
)


def passing(jobs: tuple[str, ...], start: int = 1) -> list[Check]:
    return [(i, job, "completed", "success", "github-actions") for i, job in enumerate(jobs, start)]


class Gh:
    def __init__(self, fixtures: Path) -> None:
        self.fixtures = fixtures

    def pull(
        self, *, head: str = HEAD, state: str = "open", draft: bool = False, base: str = BASE
    ) -> None:
        body = {
            "state": state,
            "draft": draft,
            "merged": False,
            "head": {"sha": head},
            "base": {"ref": base},
        }
        self._write(f"repos/{REPO}/pulls/{PR}", json.dumps(body))

    def checks(self, runs: list[Check], head: str = HEAD) -> None:
        lines = [
            "\t".join((str(i), name, status, concl, app)) for i, name, status, concl, app in runs
        ]
        self._write(
            f"repos/{REPO}/commits/{head}/check-runs", "".join(f"{line}\n" for line in lines)
        )

    def green(self) -> None:
        self.checks(passing(REQUIRED))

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


def try_step(
    run: Run, name: str, agent: str, result: str = "done", evidence: str = "commit:abc1234"
) -> tuple[int, str, str]:
    return run("step", 1, name, "--agent", agent, "--evidence", evidence, "--result", result)


def step(run: Run, name: str, agent: str, result: str = "done") -> None:
    code, _, err = try_step(run, name, agent, result)
    assert code == 0, err


def claim(run: Run) -> None:
    assert run("claim", 1, "--playbook", "feature", "--agent", "impl-agent")[0] == 0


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


def log_steps(run: Run, *, skip: tuple[str, ...] = (), planning: str = "architect") -> None:
    claim(run)
    for name in ("bound", "how", planning, "implement", "self-proof"):
        if name not in skip:
            step(run, name, "impl-agent" if name in ("implement", "self-proof") else "planner")
    for name in ("deslop", "no-comments", "interrogate"):
        if name not in skip:
            step(run, name, "reviewer")


def ok_lane(run: Run, repo: Path, name: str, focus: str, agent: str) -> None:
    code, _, err = lane(run, repo, name, focus, agent)
    assert code == 0, err


def ok_lanes(run: Run, repo: Path, plan: tuple[tuple[str, str, str], ...] = LANE_PLAN) -> None:
    for name, focus, agent in plan:
        ok_lane(run, repo, name, focus, agent)


def full_ledger(run: Run, repo: Path) -> None:
    log_steps(run)
    ok_lanes(run, repo)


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
        "rows=15",
    ]
    last = json.loads(lines(repo)[-1])
    assert (last["kind"], last["head"], last["result"]) == ("gate", HEAD, f"PASS tip={tip}")
    assert run("verify", 1)[1] == "OK: 15 rows verified\n"


def test_a_refused_gate_appends_nothing(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.pull(draft=True)
    before = lines(repo)

    assert gate(run)[0] == 1
    assert lines(repo) == before


def test_a_lane_logged_while_gh_is_being_read_still_refuses(
    run: Run, repo: Path, gh: Gh, monkeypatch: pytest.MonkeyPatch
) -> None:
    full_ledger(run, repo)

    def racing_checks(*_: object) -> list[str]:
        assert lane(run, repo, "gates", "g1", "late-agent", "FAIL")[0] == 0
        return []

    monkeypatch.setattr(receipts, "check_reasons", racing_checks)
    before = len(lines(repo))

    code, _, err = gate(run)

    assert code == 1
    assert reasons(err) == ["FAIL at head: gates/g1 (row 15)"]
    assert len(lines(repo)) == before + 1
    assert json.loads(lines(repo)[-1])["kind"] == "lane"


def test_an_edited_row_breaks_the_chain(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    path = ledger_file(repo)
    path.write_text(path.read_text().replace('"result": "PASS"', '"result": "PASS+NOTES"', 1))

    code, _, err = gate(run)

    assert code == 1
    assert "row 10: hash mismatch, row was edited" in reasons(err)


def test_a_deleted_tail_lane_row_refuses_via_its_orphan_blob(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    assert lane(run, repo, "audit", "perf", "a3", "FAIL")[0] == 0
    sha = json.loads(lines(repo)[-1])["evidence"]["sha256"]
    ledger_file(repo).write_text("\n".join(lines(repo)[:-1]) + "\n")

    code, _, err = gate(run)

    assert code == 1
    assert reasons(err) == [f"evidence blob {sha} has no row (a removed row?)"]


def test_a_deleted_middle_row_is_a_gap(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    kept = lines(repo)
    ledger_file(repo).write_text("\n".join(kept[:3] + kept[4:]) + "\n")

    code, _, err = run("verify", 1)

    assert code == 1
    assert "row 4: n is 5, expected 4" in reasons(err)


def test_a_changed_evidence_file_is_caught(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    row = json.loads(lines(repo)[9])
    sha = row["evidence"]["sha256"]
    (repo / ".git" / "receipts" / "1" / sha).write_text("rewritten after the fact\n")

    code, _, err = gate(run)

    assert code == 1
    assert f"row 10: evidence file {sha} changed" in reasons(err)


def test_a_torn_blob_is_rewritten_instead_of_trusted(run: Run, repo: Path) -> None:
    claim(run)
    evidence = repo / "evidence.txt"
    evidence.write_text("hello")
    blobs = repo / ".git" / "receipts" / "1"
    blobs.mkdir(parents=True)
    (blobs / receipts.digest(b"hello")).write_text("hel")

    assert try_step(run, "bound", "a", "done", str(evidence))[0] == 0
    assert run("verify", 1)[1] == "OK: 2 rows verified\n"


def test_a_missing_evidence_file_is_caught(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    sha = json.loads(lines(repo)[9])["evidence"]["sha256"]
    (repo / ".git" / "receipts" / "1" / sha).unlink()

    assert f"row 10: evidence file {sha} is missing" in reasons(run("verify", 1)[2])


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


def test_a_null_draft_flag_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    body = {
        "state": "open",
        "draft": None,
        "merged": False,
        "head": {"sha": HEAD},
        "base": {"ref": BASE},
    }
    gh._write(f"repos/{REPO}/pulls/{PR}", json.dumps(body))

    assert reasons(gate(run)[2]) == [f"PR #{PR} is a draft"]


def test_a_closed_pr_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.pull(state="closed")

    assert reasons(gate(run)[2]) == [f"PR #{PR} is closed, not open"]


def test_a_check_runs_failure_is_a_usage_error_and_appends_nothing(
    run: Run, repo: Path, gh: Gh
) -> None:
    full_ledger(run, repo)
    (gh.fixtures / f"repos__{REPO.replace('/', '__')}__commits__{HEAD}__check-runs").unlink()
    before = lines(repo)

    code, _, err = gate(run)

    assert code == 2
    assert err.startswith(f"error: gh api repos/{REPO}/commits/{HEAD}/check-runs failed")
    assert lines(repo) == before


def test_without_file_locking_nothing_is_written(
    run: Run, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(receipts, "fcntl", None)
    monkeypatch.setattr(receipts, "msvcrt", None)

    code, _, err = run("claim", 1, "--playbook", "feature", "--agent", "impl-agent")

    assert (code, err) == (2, "error: no file locking available here; refusing to write unlocked\n")
    assert not ledger_file(repo).exists()


def test_a_pending_rerun_hides_an_older_success(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.checks([*passing(REQUIRED), (99, REQUIRED[0], "in_progress", "", "github-actions")])

    assert reasons(gate(run)[2]) == [f"required check {REQUIRED[0]} is in_progress"]


def test_a_failed_required_check_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.checks(
        [(1, REQUIRED[0], "completed", "failure", "github-actions"), *passing(REQUIRED[1:], 2)]
    )

    assert reasons(gate(run)[2]) == [f"required check {REQUIRED[0]} is failure"]


def test_a_missing_required_check_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.checks(passing(REQUIRED[1:]))

    assert reasons(gate(run)[2]) == [f"required check {REQUIRED[0]} is missing"]


def test_a_same_named_run_from_another_app_is_ignored(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.checks([*passing(REQUIRED[1:]), (99, REQUIRED[0], "completed", "success", "some-other-app")])

    assert reasons(gate(run)[2]) == [f"required check {REQUIRED[0]} is missing"]


def test_a_missing_step_refuses(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run, skip=("how",))
    ok_lanes(run, repo)

    code, _, err = gate(run)

    assert code == 1
    assert reasons(err) == ["missing step: how"]


def test_a_ledger_with_no_swarm_step_passes_the_gate(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)

    assert "swarm" not in [json.loads(line)["name"] for line in lines(repo)]
    assert gate(run)[0] == 0


def test_an_optional_step_is_not_required_and_either_alternative_counts(
    run: Run, repo: Path, gh: Gh
) -> None:
    log_steps(run, planning="arena")
    ok_lanes(run, repo)

    assert gate(run)[0] == 0


def test_a_step_logged_after_the_first_lane_does_not_count(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run, skip=("interrogate",))
    ok_lane(run, repo, "gates", "main", "lane-gates")
    step(run, "interrogate", "reviewer")

    assert "missing step: interrogate" in reasons(gate(run)[2])


def test_only_ui_proof_and_lab_may_be_skipped(run: Run, repo: Path) -> None:
    claim(run)

    code, _, err = try_step(run, "deslop", "a", "skipped: not needed this time around")
    assert (code, reasons(err)) == (1, ["step deslop may not be skipped"])

    code, _, err = try_step(run, "lab", "a", "skipped: no")
    assert (code, reasons(err)) == (1, ["skip of lab needs a reason of at least 12 characters"])

    step(run, "lab", "a", "skipped: no audio change in this diff")


def test_a_skip_in_any_case_is_judged_like_a_skip(run: Run, repo: Path, gh: Gh) -> None:
    claim(run)
    code, _, err = try_step(run, "interrogate", "a", "SKIPPED: did not run it")
    assert (code, reasons(err)) == (1, ["step interrogate may not be skipped"])

    code, _, err = try_step(run, "lab", "a", "  Skipped:   ")
    assert (code, reasons(err)) == (1, ["skip of lab needs a reason of at least 12 characters"])

    ledger = receipts.open_ledger(1)
    forged = receipts.Draft("step", "interrogate", "reviewer", "SKIPPED: did not run it")
    receipts.append(ledger, lambda rows: forged)
    assert "step interrogate may not be skipped" in reasons(gate(run)[2])


def test_a_forged_illegal_skip_is_caught_at_the_gate(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    forged = receipts.Draft("step", "interrogate", "reviewer", "skipped: because we felt like it")
    receipts.append(receipts.open_ledger(1), lambda rows: forged)

    assert "step interrogate may not be skipped" in reasons(gate(run)[2])


def test_reserved_step_names_are_refused(run: Run, repo: Path) -> None:
    claim(run)

    for name in ("claim", "gate"):
        code, _, err = try_step(run, name, "a", "x")
        assert (code, reasons(err)) == (1, [f"step name {name} is reserved"])


def test_a_step_needs_a_claim_and_real_evidence(run: Run, repo: Path) -> None:
    code, _, err = try_step(run, "bound", "a", "x")
    assert (code, reasons(err)) == (1, ["row 1 must be a claim; run `claim` first"])

    claim(run)
    code, _, err = try_step(run, "bound", "a", "x", evidence="nowhere.txt")
    assert code == 1
    assert "nowhere.txt is not a non-empty file" in err


def test_the_implementer_may_not_run_a_lane(run: Run, repo: Path) -> None:
    log_steps(run)

    code, _, err = lane(run, repo, "audit", "security", "Impl_Agent")

    assert (code, reasons(err)) == (
        1,
        ["agent Impl_Agent implemented this issue and may not run a lane"],
    )


def test_an_earlier_implementer_may_not_run_a_lane_after_a_handover(run: Run, repo: Path) -> None:
    log_steps(run)
    step(run, "implement", "impl2")

    code, _, err = lane(run, repo, "gates", "main", "impl-agent")

    assert (code, reasons(err)) == (
        1,
        ["agent impl-agent implemented this issue and may not run a lane"],
    )


def test_an_agent_that_reviewed_may_not_run_a_lane(run: Run, repo: Path) -> None:
    log_steps(run)

    code, _, err = lane(run, repo, "gates", "main", "planner")

    assert (code, reasons(err)) == (
        1,
        ["agent planner reviewed this issue and may not run a lane"],
    )


def test_an_earlier_implementer_who_reviews_is_caught_at_the_gate(
    run: Run, repo: Path, gh: Gh
) -> None:
    full_ledger(run, repo)
    step(run, "implement", "impl2")
    step(run, "deslop", "impl-agent")

    assert "implementer impl-agent also logged step deslop" in reasons(gate(run)[2])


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
    ok_lanes(run, repo)

    assert "implementer impl-agent also logged step deslop" in reasons(gate(run)[2])


def test_review_steps_logged_before_the_implement_row_refuse(run: Run, repo: Path, gh: Gh) -> None:
    claim(run)
    for name, agent in (
        ("bound", "planner"),
        ("how", "planner"),
        ("architect", "planner"),
        ("deslop", "reviewer"),
        ("no-comments", "reviewer"),
        ("implement", "impl-agent"),
        ("self-proof", "impl-agent"),
        ("interrogate", "reviewer"),
    ):
        step(run, name, agent)
    ok_lanes(run, repo)

    assert reasons(gate(run)[2]) == [
        "every deslop row comes before the implement row",
        "every no-comments row comes before the implement row",
    ]


def test_an_agent_cannot_serve_two_heads(run: Run, repo: Path) -> None:
    log_steps(run)
    ok_lane(run, repo, "gates", "main", "lane-gates")

    code, _, err = lane(run, repo, "live", "main", "Lane-Gates", head=OTHER_HEAD)

    assert code == 1
    assert reasons(err) == [f"agent Lane-Gates already has row 10 at head {HEAD}"]


def test_a_duplicate_output_is_refused_even_with_different_whitespace(run: Run, repo: Path) -> None:
    log_steps(run)
    assert lane(run, repo, "gates", "main", "lane-gates", text="all  green\nnothing else\n")[0] == 0

    code, _, err = lane(run, repo, "live", "main", "lane-live", text="all green nothing   else")

    assert (code, reasons(err)) == (1, ["output duplicates row 10 (gates/main) at this head"])


def test_a_lane_warns_about_steps_not_yet_logged(run: Run, repo: Path) -> None:
    claim(run)

    code, _, err = lane(run, repo, "gates", "main", "lane-gates")

    assert code == 0
    assert err.strip() == (
        "WARN: steps not yet logged: bound, how, architect|arena, implement, self-proof, "
        "deslop, no-comments, interrogate"
    )


def test_one_audit_focus_is_not_enough(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run)
    ok_lanes(run, repo, LANE_PLAN[:-1])

    assert reasons(gate(run)[2]) == ["audit needs 2 distinct focus values, found 1"]


def test_audit_foci_that_differ_only_in_case_count_once(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run)
    plan = (*LANE_PLAN[:-1], ("audit", "Security", "lane-audit-b"))
    ok_lanes(run, repo, plan)

    assert reasons(gate(run)[2]) == ["audit needs 2 distinct focus values, found 1"]


def test_a_blank_focus_is_refused(run: Run, repo: Path) -> None:
    log_steps(run)

    code, _, err = lane(run, repo, "gates", "  ", "lane-gates")

    assert (code, reasons(err)) == (1, ["focus is required"])


def test_a_fail_superseded_by_a_pass_still_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    assert lane(run, repo, "gates", "main", "lane-failed", "FAIL")[0] == 0
    ok_lane(run, repo, "gates", "main", "lane-fresh")

    code, _, err = gate(run)

    assert code == 1
    assert reasons(err) == ["FAIL at head: gates/main (row 15)"]


def test_an_error_rerun_by_a_fresh_agent_passes(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run)
    assert lane(run, repo, "gates", "main", "lane-flaky", "ERROR")[0] == 0
    ok_lane(run, repo, "gates", "main", "lane-fresh")
    ok_lanes(run, repo, LANE_PLAN[1:])

    assert gate(run)[0] == 0


def test_an_unresolved_error_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    assert lane(run, repo, "gates", "main", "lane-flaky", "ERROR")[0] == 0

    assert reasons(gate(run)[2]) == ["gates/main latest result is ERROR (row 15)"]


def test_an_error_rerun_by_the_same_agent_refuses(run: Run, repo: Path, gh: Gh) -> None:
    log_steps(run)
    assert lane(run, repo, "gates", "main", "lane-gates", "ERROR")[0] == 0
    assert lane(run, repo, "gates", "main", "lane-gates", text="second try, green")[0] == 0
    ok_lanes(run, repo, LANE_PLAN[1:])

    assert reasons(gate(run)[2]) == ["agent lane-gates has lane rows 10 and 11 at head"]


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
    claim(run)
    code, out, _ = run("claim", 1, "--playbook", "feature", "--agent", "someone-else")

    assert (code, out) == (0, "issue 1 is already claimed as feature\n")
    assert len(lines(repo)) == 1


def test_a_second_claim_with_another_playbook_refuses(run: Run, repo: Path) -> None:
    claim(run)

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


def test_a_clock_that_steps_back_does_not_break_the_chain(
    run: Run, repo: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    log_steps(run)
    monkeypatch.setattr(receipts, "now", lambda: "2000-01-01T00:00:00.000000Z")

    assert try_step(run, "pin", "a", "x")[0] == 0
    assert run("verify", 1)[1] == "OK: 10 rows verified\n"


def test_a_broken_chain_refuses_new_rows(run: Run, repo: Path) -> None:
    log_steps(run)
    path = ledger_file(repo)
    path.write_text(path.read_text().replace("planner", "intruder", 1))

    code, _, err = try_step(run, "pin", "a", "x")

    assert code == 1
    assert reasons(err) == ["ledger is broken, not appending: row 2: hash mismatch, row was edited"]


def test_an_unparseable_line_is_reported(run: Run, repo: Path) -> None:
    log_steps(run)
    with ledger_file(repo).open("a") as handle:
        handle.write("not json\n")

    assert reasons(run("verify", 1)[2]) == ["line 10: unparseable"]


def test_a_row_with_a_wrong_field_type_is_one_unparseable_line(run: Run, repo: Path) -> None:
    log_steps(run)
    row = json.loads(lines(repo)[0])
    row["ts"] = 5
    with ledger_file(repo).open("a") as handle:
        handle.write(json.dumps(row) + "\n")

    code, _, err = run("verify", 1)

    assert (code, err) == (1, "REFUSE: line 10: unparseable\n")


def test_a_non_utf8_byte_is_one_unparseable_line(run: Run, repo: Path) -> None:
    log_steps(run)
    with ledger_file(repo).open("ab") as handle:
        handle.write(b"\xff\xfe\n")

    code, _, err = run("verify", 1)

    assert (code, err) == (1, "REFUSE: line 10: unparseable\n")


def test_a_hung_gh_is_a_usage_error(
    run: Run, repo: Path, gh: Gh, monkeypatch: pytest.MonkeyPatch
) -> None:
    full_ledger(run, repo)

    real_run = subprocess.run

    def hang(cmd: list[str], **kwargs: object) -> subprocess.CompletedProcess[str]:
        if cmd[0] == "gh":
            raise subprocess.TimeoutExpired("gh", 120)
        return real_run(cmd, **kwargs)  # type: ignore[call-overload,no-any-return]

    monkeypatch.setattr(receipts.subprocess, "run", hang)

    code, _, err = gate(run)

    assert (code, err) == (2, f"error: gh api repos/{REPO}/pulls/{PR} timed out\n")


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
    claim(run)

    monkeypatch.chdir(linked)

    assert run("verify", 1)[1] == "OK: 1 rows verified\n"


def test_a_lookalike_origin_url_is_not_read_as_github(repo: Path, run: Run) -> None:
    subprocess.run(
        ["git", "remote", "set-url", "origin", f"https://evil.example/github.com/{REPO}"],
        cwd=repo,
        check=True,
    )

    code, _, err = run("gate", 1, "--pr", PR, "--head", HEAD)

    assert code == 2
    assert err.startswith("error: cannot read OWNER/NAME from origin")


def test_origin_repo_reads_https_and_ssh_remotes(repo: Path) -> None:
    assert receipts.origin_repo() == REPO
    subprocess.run(
        ["git", "remote", "set-url", "origin", f"https://github.com/{REPO}.git"],
        cwd=repo,
        check=True,
    )
    assert receipts.origin_repo() == REPO


def test_credentials_in_an_unreadable_origin_url_are_not_echoed(repo: Path, run: Run) -> None:
    subprocess.run(
        ["git", "remote", "set-url", "origin", "https://user:tok123@ghe.example.com/o/r.git"],
        cwd=repo,
        check=True,
    )

    code, _, err = run("gate", 1, "--pr", PR, "--head", HEAD)

    assert code == 2
    assert "tok123" not in err
    assert "https://ghe.example.com/o/r.git" in err


def test_credentials_in_git_stderr_are_not_echoed(monkeypatch: pytest.MonkeyPatch) -> None:
    failed = subprocess.CompletedProcess(
        [], 128, "", "fatal: unable to access 'https://tok123@ghe.example.com/o/r.git/'"
    )
    monkeypatch.setattr(subprocess, "run", lambda *a, **k: failed)

    with pytest.raises(receipts.UsageError) as caught:
        receipts.git("fetch")

    assert str(caught.value) == (
        "git fetch failed: fatal: unable to access 'https://ghe.example.com/o/r.git/'"
    )


@pytest.mark.parametrize("bad", ["evil", "a/b/c", "a/../../x", "a b/c", "/x", "a/"])
def test_a_malformed_repo_flag_exits_2(run: Run, repo: Path, gh: Gh, bad: str) -> None:
    full_ledger(run, repo)

    with pytest.raises(SystemExit) as caught:
        run("gate", 1, "--pr", PR, "--head", HEAD, "--repo", bad)

    assert caught.value.code == 2


def test_a_repo_flag_other_than_origin_exits_2_and_appends_nothing(
    run: Run, repo: Path, gh: Gh
) -> None:
    full_ledger(run, repo)
    before = lines(repo)

    code, _, err = run("gate", 1, "--pr", PR, "--head", HEAD, "--repo", "attacker/fork")

    assert (code, err) == (2, f"error: --repo attacker/fork is not the origin repo {REPO}\n")
    assert lines(repo) == before


def test_a_repo_flag_equal_to_origin_in_other_case_passes(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)

    code, _, err = run("gate", 1, "--pr", PR, "--head", HEAD, "--repo", REPO.upper())

    assert (code, err) == (0, "")


def test_a_pr_targeting_another_branch_refuses(run: Run, repo: Path, gh: Gh) -> None:
    full_ledger(run, repo)
    gh.pull(base="release-x")
    before = lines(repo)

    code, _, err = gate(run)

    assert code == 1
    assert reasons(err) == [f"PR #{PR} targets release-x, not {BASE}"]
    assert lines(repo) == before


def test_an_empty_required_jobs_list_refuses(
    run: Run, repo: Path, gh: Gh, monkeypatch: pytest.MonkeyPatch
) -> None:
    full_ledger(run, repo)
    config = replace(receipts.branches.load(), required_jobs=())
    monkeypatch.setattr(receipts.branches, "load", lambda: config)
    before = lines(repo)

    code, _, err = gate(run)

    assert code == 1
    assert reasons(err) == ["no required_jobs are configured, so no check can be required"]
    assert lines(repo) == before
